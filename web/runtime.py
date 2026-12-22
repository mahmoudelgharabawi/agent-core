"""Background jobs and shared state for the chat site.

The browser talks to one conversation at a time. This module continues that
session, keeps the sidebar history, and runs due timers while the site is open.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import deque
from datetime import datetime

import re

from agent.config.paths import PROMPTS, prepare
from agent.db.store import (
    chat_messages,
    chat_title,
    claim_due,
    delete_chat,
    get_chat,
    list_chats,
    mark_chat_read,
    save_chat,
)
from agent.model import gemini as llm
from agent.schedule.jobs import list_timers, run_turn
from agent.utils.logger import get_logger

TURN_LOCK = threading.Lock()
LOG_LIMIT = 200

_logs = deque(maxlen=LOG_LIMIT)
_jobs = {}
_watch_stop = threading.Event()
_watch_thread = None
_telegram_thread = None
_telegram_error = None
_lock = threading.Lock()
_watch_started = False


class _LogBuffer(logging.Handler):
    def emit(self, record):
        _logs.append(
            {
                "time": datetime.now().strftime("%H:%M:%S"),
                "level": record.levelname,
                "name": record.name,
                "message": record.getMessage(),
            }
        )


def attach_logs():
    handler = _LogBuffer()
    handler.setLevel(logging.INFO)
    for name in ("agent", "schedule", "telegram"):
        logger = get_logger(name)
        if not any(isinstance(item, _LogBuffer) for item in logger.handlers):
            logger.addHandler(handler)


def logs():
    return list(_logs)


def status():
    cfg = llm.config()
    return {
        "api_key": bool(cfg["api_key"]),
        "fast": cfg["fast"],
        "heavy": cfg["heavy"],
        "backup": cfg["backup"],
        "watch": watch_running(),
        "telegram": telegram_running(),
        "telegram_error": _telegram_error,
        "busy": TURN_LOCK.locked(),
        "timers": list_timers(),
    }


def chats():
    return list_chats()


def chat(chat_id):
    row = get_chat(chat_id)
    if row is None:
        return None
    row["messages"] = chat_messages(chat_id)
    mark_chat_read(chat_id)
    row["unread"] = 0
    return row


def remove_chat(chat_id):
    return delete_chat(chat_id)


def start_chat(prompt, chat_id=None, model=None):
    prompt = (prompt or "").strip()
    if not prompt:
        return None, "Write a message first."
    if chat_id and get_chat(chat_id) is None and not chat_messages(chat_id):
        return None, "That chat is gone. Start a new one."
    job_id = uuid.uuid4().hex[:10]
    job = {
        "id": job_id,
        "status": "running",
        "prompt": prompt,
        "chat_id": chat_id or "",
        "model": model or "",
        "reply": "",
        "error": "",
    }
    with _lock:
        _jobs[job_id] = job
    thread = threading.Thread(
        target=_run_chat, args=(job_id, prompt, chat_id, model), daemon=True
    )
    thread.start()
    return job, None


def chat_job(job_id):
    with _lock:
        job = _jobs.get(job_id)
        return dict(job) if job else None


def _run_chat(job_id, prompt, chat_id, model=None):
    outcome = {}
    try:
        with TURN_LOCK:
            reply = run_turn(
                prompt,
                model=model or None,
                session_id=chat_id or None,
                outcome=outcome,
            )
        session_id = outcome.get("session_id") or chat_id
        save_chat(session_id, chat_title(prompt) if not chat_id else None)
        mark_chat_read(session_id)
        with _lock:
            job = _jobs[job_id]
            job["status"] = "done"
            job["reply"] = reply
            job["chat_id"] = session_id
    except Exception as error:
        with _lock:
            job = _jobs[job_id]
            job["status"] = "error"
            job["error"] = str(error)


def watch_running():
    return _watch_thread is not None and _watch_thread.is_alive()


def telegram_running():
    return _telegram_thread is not None and _telegram_thread.is_alive()


def ensure_watch():
    """Start the timer loop once when the site opens, unless Telegram owns it."""
    global _watch_started
    if _watch_started or telegram_running() or watch_running():
        return
    start_watch()
    _watch_started = True


def start_watch():
    global _watch_thread
    if telegram_running():
        return "Telegram is already running. It fires due jobs itself, so the watcher stays off."
    if watch_running():
        return "The watcher is already running."
    _watch_stop.clear()
    _watch_thread = threading.Thread(target=_watch_loop, daemon=True)
    _watch_thread.start()
    return "Watcher started. Due jobs will run here."


def stop_watch():
    if not watch_running():
        return "The watcher is not running."
    _watch_stop.set()
    return "Watcher stopping."


def _watch_loop():
    log = get_logger("schedule")
    log.info("watching")
    while not _watch_stop.is_set():
        _fire_due()
        _watch_stop.wait(1)
    log.info("watcher stopped")


def _fire_due():
    log = get_logger("schedule")
    for job in claim_due():
        repeat = f", {job['cron']}" if job["cron"] else ""
        log.info("job #%s fired", job["id"])
        text = f"A scheduled job has fired (job #{job['id']}{repeat}): {job['prompt']}"
        outcome = {}
        try:
            with TURN_LOCK:
                reply = run_turn(text, job["model"], outcome=outcome)
            session_id = outcome.get("session_id")
            if session_id:
                save_chat(session_id, chat_title(job["prompt"]))
            log.info("job #%s done: %s", job["id"], (reply or "")[:80])
        except Exception as error:
            log.error("job #%s failed: %s", job["id"], error)


def start_telegram():
    global _telegram_thread, _telegram_error
    if watch_running():
        stop_watch()
        _watch_stop.wait(1.2)
    if telegram_running():
        return "Telegram is already running."
    _telegram_error = None

    def _run():
        global _telegram_error
        from agent.channels.telegram import serve

        try:
            serve()
        except SystemExit as error:
            _telegram_error = str(error)
        except Exception as error:
            _telegram_error = str(error)

    _telegram_thread = threading.Thread(target=_run, daemon=True)
    _telegram_thread.start()
    time.sleep(0.4)
    if _telegram_error:
        return _telegram_error
    if not telegram_running():
        return _telegram_error or "Telegram did not start."
    return "Telegram is running. Message the bot to start a turn."


def list_skills():
    rows = []
    root = PROMPTS / "skills"
    if not root.is_dir():
        return rows
    for folder in sorted(root.iterdir()):
        path = folder / "SKILL.md"
        if not path.is_file():
            continue
        description = ""
        text = path.read_text()
        if text.startswith("---"):
            for line in text.split("---", 2)[1].splitlines():
                if line.startswith("description:"):
                    description = line.split(":", 1)[1].strip()
        rows.append({"name": folder.name, "description": description})
    return rows


def add_skill(name, description, body):
    slug = re.sub(r"[^a-z0-9-]+", "-", (name or "").strip().lower()).strip("-")
    if not slug:
        return None, "Give the skill a short name, such as notes."
    description = (description or "").strip() or slug
    body = (body or "").strip()
    if not body:
        return None, "Write the skill instructions."
    folder = PROMPTS / "skills" / slug
    path = folder / "SKILL.md"
    if path.exists():
        return None, f"A skill named {slug} already exists."
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\nname: {slug}\ndescription: {description}\n---\n\n# {slug}\n\n{body}\n",
        encoding="utf-8",
    )
    return {"name": slug, "description": description}, None
