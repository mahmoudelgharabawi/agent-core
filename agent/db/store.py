"""SQLite storage for sessions, transcripts, tasks, and the inbox.

`events` is the inbox: a Telegram message, a timer, or a typed line waits here
until a turn claims it. `outbox` is the reply, waiting for the channel to send it.

Same setup as the original harness database: one file, WAL, autocommit,
rows as dicts. The file is run/agent.db.
"""

import json
import sqlite3
import threading
from datetime import datetime, timezone

from croniter import croniter

from agent.config.paths import HOME

DB_TIME = "%Y-%m-%d %H:%M:%S"

DB_PATH = HOME / "agent.db"
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id         TEXT PRIMARY KEY,
    model      TEXT NOT NULL,
    messages   TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS transcripts (
    id         INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    who        TEXT NOT NULL,
    text       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS tasks (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    description TEXT NOT NULL,
    finished    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS task_log (
    id         INTEGER PRIMARY KEY,
    task_id    TEXT NOT NULL,
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    source     TEXT NOT NULL,
    text       TEXT NOT NULL,
    model      TEXT,
    status     TEXT NOT NULL DEFAULT 'pending',
    reply      TEXT,
    session_id TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS outbox (
    id         INTEGER PRIMARY KEY,
    channel    TEXT NOT NULL,
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'pending',
    in_chat    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS timers (
    id         INTEGER PRIMARY KEY,
    prompt     TEXT NOT NULL,
    due_at     TEXT NOT NULL,
    cron       TEXT,
    model      TEXT NOT NULL DEFAULT 'gemini-3.5-flash',
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS chats (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    last_read_id INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
"""
_locks = {}


def session_lock(session_id):
    return _locks.setdefault(session_id, threading.Lock())


def connect():
    HOME.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(DB_PATH, isolation_level=None, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript(SCHEMA)
    columns = [row[1] for row in db.execute("PRAGMA table_info(chats)")]
    if "last_read_id" not in columns:
        db.execute("ALTER TABLE chats ADD COLUMN last_read_id INTEGER NOT NULL DEFAULT 0")
    return db


def load_messages(session_id):
    if not session_id:
        return None
    db = connect()
    try:
        row = db.execute(
            "SELECT messages FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()
    finally:
        db.close()
    if row is None:
        return None
    try:
        data = json.loads(row["messages"])
    except ValueError:
        return None
    return data if isinstance(data, list) else None


def save_messages(session_id, messages, model):
    payload = json.dumps(messages, ensure_ascii=False)
    db = connect()
    try:
        with session_lock(session_id):
            db.execute(
                """INSERT INTO sessions (id, model, messages, updated_at)
                   VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT(id) DO UPDATE SET
                     model = excluded.model,
                     messages = excluded.messages,
                     updated_at = CURRENT_TIMESTAMP""",
                (session_id, model, payload),
            )
    finally:
        db.close()


def append_transcript(session_id, who, text):
    """Plain text of what was said. Tool calls stay out on purpose."""
    db = connect()
    try:
        db.execute(
            "INSERT INTO transcripts (session_id, who, text) VALUES (?, ?, ?)",
            (session_id, who, text),
        )
    finally:
        db.close()


def start_task(session_id, task_id, description):
    db = connect()
    try:
        db.execute(
            "INSERT INTO tasks (id, session_id, description) VALUES (?, ?, ?)",
            (task_id, session_id, description),
        )
    finally:
        db.close()


def log_task(task_id, message):
    db = connect()
    try:
        db.execute(
            "INSERT INTO task_log (task_id, message) VALUES (?, ?)",
            (task_id, json.dumps(message, ensure_ascii=False)),
        )
    finally:
        db.close()


def finish_task(task_id):
    db = connect()
    try:
        db.execute("UPDATE tasks SET finished = 1 WHERE id = ?", (task_id,))
    finally:
        db.close()


def add_timer(prompt, due_at, model, cron=None):
    db = connect()
    try:
        cursor = db.execute(
            "INSERT INTO timers (prompt, due_at, cron, model) VALUES (?, ?, ?, ?)",
            (prompt, due_at, cron, model),
        )
        row = db.execute(
            "SELECT * FROM timers WHERE id = ?", (cursor.lastrowid,)
        ).fetchone()
        return dict(row)
    finally:
        db.close()


def pending_timers():
    db = connect()
    try:
        return [
            dict(row)
            for row in db.execute(
                "SELECT * FROM timers WHERE status = 'pending' ORDER BY due_at"
            )
        ]
    finally:
        db.close()


def pending_schedule_count():
    db = connect()
    try:
        return db.execute(
            "SELECT count(*) AS n FROM timers WHERE cron IS NOT NULL AND status = 'pending'"
        ).fetchone()["n"]
    finally:
        db.close()


def cancel_timer(timer_id):
    db = connect()
    try:
        cursor = db.execute(
            "UPDATE timers SET status = 'cancelled' WHERE id = ? AND status = 'pending'",
            (timer_id,),
        )
        return cursor.rowcount > 0
    finally:
        db.close()


def enqueue_due_timers(source):
    """Turn due timers into inbox events for this channel.

    A one-shot timer is marked fired. A cron timer stays pending and its next
    time is counted from now. The insert and the update commit together.
    """
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT * FROM timers WHERE status = 'pending' AND due_at <= datetime('now')"
        ).fetchall()
        fired = []
        for timer in rows:
            if timer["cron"]:
                db.execute(
                    "UPDATE timers SET due_at = ? WHERE id = ?",
                    (next_run(timer["cron"]), timer["id"]),
                )
                what = f"A schedule you set has fired (timer #{timer['id']}, {timer['cron']})"
            else:
                db.execute(
                    "UPDATE timers SET status = 'fired' WHERE id = ?", (timer["id"],)
                )
                what = f"A follow-up you scheduled has fired (timer #{timer['id']})"
            db.execute(
                "INSERT INTO events (source, text, model) VALUES (?, ?, ?)",
                (source, f"{what}: {timer['prompt']}", timer["model"]),
            )
            fired.append(timer["id"])
        db.execute("COMMIT")
        return fired
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def add_event(source, text, model=None):
    """A new inbox row. The channel that received the message is `source`."""
    db = connect()
    try:
        cursor = db.execute(
            "INSERT INTO events (source, text, model) VALUES (?, ?, ?)",
            (source, text, model),
        )
        return cursor.lastrowid
    finally:
        db.close()


def recover_events():
    """A crash left these rows processing. Put them back so they run again."""
    db = connect()
    try:
        cursor = db.execute(
            "UPDATE events SET status = 'pending' WHERE status = 'processing'"
        )
        return cursor.rowcount
    finally:
        db.close()


def claim_event():
    """The oldest pending event, now marked processing. None when the inbox is empty."""
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute(
            "SELECT * FROM events WHERE status = 'pending' ORDER BY id LIMIT 1"
        ).fetchone()
        if row is None:
            db.execute("COMMIT")
            return None
        db.execute("UPDATE events SET status = 'processing' WHERE id = ?", (row["id"],))
        db.execute("COMMIT")
        return dict(row)
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def latest_session(source):
    """The session the last finished event from this channel continued."""
    db = connect()
    try:
        row = db.execute(
            """SELECT session_id FROM events
               WHERE source = ? AND session_id IS NOT NULL AND status = 'done'
               ORDER BY id DESC LIMIT 1""",
            (source,),
        ).fetchone()
        return row["session_id"] if row else None
    finally:
        db.close()


def finish_event(event_id, reply, session_id=None, status="done"):
    db = connect()
    try:
        db.execute(
            "UPDATE events SET status = ?, reply = ?, session_id = ? WHERE id = ?",
            (status, reply, session_id, event_id),
        )
    finally:
        db.close()


def add_outbox(channel, text):
    """A reply waiting for the channel to send it."""
    db = connect()
    try:
        cursor = db.execute(
            "INSERT INTO outbox (channel, text) VALUES (?, ?)",
            (channel, text),
        )
        return cursor.lastrowid
    finally:
        db.close()


def pending_outbox(channel):
    db = connect()
    try:
        return [
            dict(row)
            for row in db.execute(
                """SELECT * FROM outbox
               WHERE channel = ? AND status = 'pending' ORDER BY id""",
                (channel,),
            )
        ]
    finally:
        db.close()


def mark_outbox_sent(row_id):
    db = connect()
    try:
        db.execute("UPDATE outbox SET status = 'sent' WHERE id = ?", (row_id,))
    finally:
        db.close()


def channel_busy(source):
    db = connect()
    try:
        row = db.execute(
            "SELECT 1 FROM events WHERE source = ? AND status = 'processing'",
            (source,),
        ).fetchone()
        return row is not None
    finally:
        db.close()


def next_run(cron):
    """The next time a cron expression matches, as a UTC database time."""
    local_now = datetime.now().astimezone()
    return (
        croniter(cron, local_now)
        .get_next(datetime)
        .astimezone(timezone.utc)
        .strftime(DB_TIME)
    )


def claim_due():
    """Take every pending timer whose time has come.

    A one-shot timer is marked fired. A cron timer stays pending and its next
    run is counted from now, so a long sleep fires once, not once per missed time.
    """
    db = connect()
    try:
        db.execute("BEGIN IMMEDIATE")
        rows = db.execute(
            "SELECT * FROM timers WHERE status = 'pending' AND due_at <= datetime('now')"
        ).fetchall()
        jobs = [dict(row) for row in rows]
        for timer in jobs:
            if timer["cron"]:
                db.execute(
                    "UPDATE timers SET due_at = ? WHERE id = ?",
                    (next_run(timer["cron"]), timer["id"]),
                )
            else:
                db.execute(
                    "UPDATE timers SET status = 'fired' WHERE id = ?", (timer["id"],)
                )
        db.execute("COMMIT")
        return jobs
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def chat_title(text):
    """A short sidebar title from the first user message."""
    line = " ".join((text or "").strip().split())
    if not line:
        return "New chat"
    return line[:48] + ("…" if len(line) > 48 else "")


def save_chat(chat_id, title=None):
    """Create or touch a saved chat. The chat id is the session id."""
    if not chat_id:
        return None
    db = connect()
    try:
        row = db.execute("SELECT id, title FROM chats WHERE id = ?", (chat_id,)).fetchone()
        if row is None:
            db.execute(
                "INSERT INTO chats (id, title) VALUES (?, ?)",
                (chat_id, title or "New chat"),
            )
        else:
            next_title = title if title and row["title"] in ("", "New chat") else row["title"]
            db.execute(
                "UPDATE chats SET title = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (next_title, chat_id),
            )
        saved = db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return dict(saved)
    finally:
        db.close()


def list_chats():
    """Saved chats, newest first, with unread agent replies."""
    db = connect()
    try:
        return [
            dict(row)
            for row in db.execute(
                """SELECT c.id, c.title, c.created_at, c.updated_at,
                          (SELECT count(*) FROM transcripts t
                           WHERE t.session_id = c.id AND t.who = 'agent'
                             AND t.id > c.last_read_id) AS unread
                   FROM chats c
                   ORDER BY c.updated_at DESC, c.created_at DESC"""
            )
        ]
    finally:
        db.close()


def get_chat(chat_id):
    if not chat_id:
        return None
    db = connect()
    try:
        row = db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
        return dict(row) if row else None
    finally:
        db.close()


def mark_chat_read(chat_id):
    """Mark every current transcript line in this chat as read."""
    if not chat_id:
        return
    db = connect()
    try:
        row = db.execute(
            "SELECT max(id) AS last_id FROM transcripts WHERE session_id = ?",
            (chat_id,),
        ).fetchone()
        db.execute(
            "UPDATE chats SET last_read_id = ? WHERE id = ?",
            (row["last_id"] or 0, chat_id),
        )
    finally:
        db.close()


def chat_messages(chat_id):
    """Plain transcript lines for one chat, oldest first."""
    db = connect()
    try:
        return [
            dict(row)
            for row in db.execute(
                """SELECT who, text, created_at FROM transcripts
                   WHERE session_id = ? ORDER BY id""",
                (chat_id,),
            )
        ]
    finally:
        db.close()


def delete_chat(chat_id):
    db = connect()
    try:
        cursor = db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        return cursor.rowcount > 0
    finally:
        db.close()


def clear_chats():
    """Remove every saved chat from the sidebar."""
    db = connect()
    try:
        db.execute("DELETE FROM chats")
    finally:
        db.close()
