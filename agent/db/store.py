"""SQLite storage for sessions, transcripts, and heavy-model tasks.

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
CREATE TABLE IF NOT EXISTS timers (
    id         INTEGER PRIMARY KEY,
    prompt     TEXT NOT NULL,
    due_at     TEXT NOT NULL,
    cron       TEXT,
    model      TEXT NOT NULL DEFAULT 'gemini-3.5-flash',
    status     TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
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
    from agent.model.gemini import config
    cfg = config()
    db.execute("UPDATE timers SET model = ? WHERE model IN ('sonnet', 'haiku')", (cfg["fast"],))
    db.execute("UPDATE timers SET model = ? WHERE model = 'opus'", (cfg["heavy"],))
    return db


def load_messages(session_id):
    if not session_id:
        return None
    db = connect()
    try:
        row = db.execute("SELECT messages FROM sessions WHERE id = ?", (session_id,)).fetchone()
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
        row = db.execute("SELECT * FROM timers WHERE id = ?", (cursor.lastrowid,)).fetchone()
        return dict(row)
    finally:
        db.close()


def pending_timers():
    db = connect()
    try:
        return [dict(row) for row in db.execute(
            "SELECT * FROM timers WHERE status = 'pending' ORDER BY due_at")]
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


def next_run(cron):
    """The next time a cron expression matches, as a UTC database time."""
    local_now = datetime.now().astimezone()
    return croniter(cron, local_now).get_next(datetime).astimezone(timezone.utc).strftime(DB_TIME)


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
                db.execute("UPDATE timers SET due_at = ? WHERE id = ?", (next_run(timer["cron"]), timer["id"]))
            else:
                db.execute("UPDATE timers SET status = 'fired' WHERE id = ?", (timer["id"],))
        db.execute("COMMIT")
        return jobs
    except Exception:
        db.execute("ROLLBACK")
        raise
    finally:
        db.close()
