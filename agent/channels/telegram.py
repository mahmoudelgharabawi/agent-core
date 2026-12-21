"""Telegram, using the same inbox as the original project.

A message becomes a row in `events` (source 'telegram').
The reply is a row in `outbox` (channel 'telegram'), and this process sends it.

    python agent/__main__.py --telegram

The bot token and the one chat allowed to talk to it live in .env:
TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID. The first chat to message the bot
is saved as TELEGRAM_CHAT_ID when that line is empty.
"""

import json
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

import truststore
from dotenv import load_dotenv

truststore.inject_into_ssl()

from agent.config.paths import HOME, ROOT, WORK
from agent.db.store import (
    add_event,
    add_outbox,
    channel_busy,
    claim_event,
    enqueue_due_timers,
    finish_event,
    latest_session,
    mark_outbox_sent,
    pending_outbox,
    recover_events,
)
from agent.schedule.jobs import run_turn
from agent.utils.logger import get_logger

log = get_logger("telegram")
load_dotenv(ROOT / ".env")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
API = f"https://api.telegram.org/bot{TOKEN}"
OFFSET_FILE = HOME / "telegram-offset"
UPLOADS = WORK / "uploads"
MAX_DOWNLOAD = 20 * 1024 * 1024


def chat_id():
    raw = (os.environ.get("TELEGRAM_CHAT_ID") or "").strip()
    return int(raw) if raw else None


def save_chat_id(value):
    """Lock the bot to this chat and remember it in .env."""
    os.environ["TELEGRAM_CHAT_ID"] = str(value)
    path = ROOT / ".env"
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    line = f"TELEGRAM_CHAT_ID={value}"
    if re.search(r"(?m)^TELEGRAM_CHAT_ID=.*$", text):
        text = re.sub(r"(?m)^TELEGRAM_CHAT_ID=.*$", line, text)
    else:
        if text and not text.endswith("\n"):
            text += "\n"
        text += line + "\n"
    path.write_text(text, encoding="utf-8")
    log.info("this bot now answers only chat %s", value)


def call(method, http_timeout=10, **params):
    request = urllib.request.Request(
        f"{API}/{method}",
        data=json.dumps(params).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=http_timeout) as response:
        body = json.load(response)
    if not body.get("ok"):
        raise RuntimeError(body.get("description") or "telegram call failed")
    return body["result"]


def save_file(message):
    """Download a photo or document into work/uploads. Returns (path, error)."""
    kinds = ["document", "photo", "voice", "audio", "video", "video_note"]
    kind = next((name for name in kinds if name in message), None)
    if not kind:
        return None, None
    file = message[kind][-1] if kind == "photo" else message[kind]
    if file.get("file_size", 0) > MAX_DOWNLOAD:
        return None, "That file is over 20 MB, the most Telegram lets a bot download."
    remote = call("getFile", file_id=file["file_id"])["file_path"]
    name = file.get("file_name") or f"{kind}{Path(remote).suffix}"
    name = re.sub(r"[^\w.-]", "_", name)
    path = UPLOADS / f"{datetime.now():%Y-%m-%d}" / f"{message['message_id']}-{name}"
    path.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://api.telegram.org/file/bot{TOKEN}/{remote}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                path.write_bytes(response.read())
            break
        except OSError:
            if attempt == 2:
                raise
            time.sleep(2)
    return path.relative_to(WORK), None


def receive():
    """Long-poll Telegram and insert each allowed message into events."""
    HOME.mkdir(parents=True, exist_ok=True)
    offset = int(OFFSET_FILE.read_text()) if OFFSET_FILE.exists() else 0
    while True:
        try:
            updates = call("getUpdates", http_timeout=40, offset=offset, timeout=30)
        except Exception as error:
            log.warning("receive failed (%s), retrying", error)
            time.sleep(5)
            continue
        for update in updates:
            offset = update["update_id"] + 1
            OFFSET_FILE.write_text(str(offset))
            message = update.get("message") or {}
            if not message:
                continue
            incoming = message["chat"]["id"]
            allowed = chat_id()
            if allowed is None:
                save_chat_id(incoming)
                allowed = incoming
            if incoming != allowed:
                log.warning("ignored a message from chat %s", incoming)
                continue
            text = message.get("text") or message.get("caption") or ""
            try:
                path, problem = save_file(message)
            except Exception as error:
                path, problem = None, f"I couldn't download that file ({error})."
            if problem:
                add_outbox("telegram", problem)
                continue
            if path:
                text = f"[The person uploaded a file. It's saved at {path}]\n{text}".strip()
            if not text:
                continue
            add_event("telegram", text)
            log.info("in %r", text[:120])
            try:
                call(
                    "setMessageReaction",
                    chat_id=incoming,
                    message_id=message["message_id"],
                    reaction=[{"type": "emoji", "emoji": "👀"}],
                )
            except Exception as error:
                log.warning("reaction failed (%s)", error)


def deliver():
    """Send pending telegram rows from the outbox, and show typing while a turn runs."""
    last_typing = 0
    while True:
        allowed = chat_id()
        if allowed is not None:
            for message in pending_outbox("telegram"):
                try:
                    text = message["text"] or ""
                    for start in range(0, max(len(text), 1), 4000):
                        call(
                            "sendMessage",
                            chat_id=allowed,
                            text=text[start : start + 4000] or "(empty)",
                        )
                except Exception as error:
                    log.warning("send failed (%s), will retry", error)
                    break
                mark_outbox_sent(message["id"])
                log.info("out %r", (message["text"] or "")[:60])
            if channel_busy("telegram") and time.time() - last_typing > 4:
                try:
                    call("sendChatAction", chat_id=allowed, action="typing")
                except Exception:
                    pass
                last_typing = time.time()
        time.sleep(1)


def for_person(error):
    """A short sentence for Telegram. The full error stays in the log."""
    text = str(error).lower()
    if "unavailable" in text or "503" in text:
        return "The model is busy right now. Send that again in a moment."
    if "free_tier" in text or "resource_exhausted" in text:
        return "The model's daily free limit is used up. Try again tomorrow."
    return "Something went wrong on my side. Please send that again."


def _fail(event, error):
    log.error("event #%s failed: %s", event["id"], error)
    finish_event(event["id"], str(error), status="failed")
    add_outbox(event["source"], for_person(error))


def work():
    """Claim inbox rows, run a turn, and put the reply in the outbox."""
    recovered = recover_events()
    if recovered:
        log.info("returned %s interrupted event(s) to pending", recovered)
    while True:
        for timer_id in enqueue_due_timers("telegram"):
            log.info("timer #%s -> inbox", timer_id)
        event = claim_event()
        if event is None:
            time.sleep(0.5)
            continue
        log.info("event #%s %s", event["id"], event["text"][:80])
        # A timer carries a model and stands alone. A chat message continues the session.
        saved = None if event.get("model") else latest_session(event["source"])
        outcome = {}
        try:
            reply = run_turn(
                event["text"],
                model=event.get("model"),
                session_id=saved,
                outcome=outcome,
            )
        except RuntimeError as error:
            if saved and "No conversation found" in str(error):
                try:
                    outcome = {}
                    reply = run_turn(event["text"], outcome=outcome)
                except RuntimeError as again:
                    _fail(event, again)
                    continue
            else:
                _fail(event, error)
                continue
        finish_event(event["id"], reply, outcome.get("session_id"))
        add_outbox(event["source"], reply or "(no reply)")


def serve():
    if not TOKEN.strip():
        raise SystemExit("telegram: no TELEGRAM_BOT_TOKEN in .env")
    try:
        me = call("getMe")
    except urllib.error.HTTPError as error:
        raise SystemExit(
            f"telegram: the bot token was rejected ({error.code})"
        ) from error
    except OSError as error:
        raise SystemExit(f"telegram: could not reach Telegram ({error})") from error
    log.info("bot @%s", me.get("username") or me.get("id"))
    if chat_id() is None:
        log.info("message the bot once; that chat becomes the only one it answers")
    threading.Thread(target=receive, daemon=True).start()
    threading.Thread(target=deliver, daemon=True).start()
    work()
