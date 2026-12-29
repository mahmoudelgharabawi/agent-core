"""Save a job for later, and run it when its time comes.

A one-shot job runs once. A cron job repeats in local time, for example
'0 8 * * *' every day at 08:00. Jobs wait in the database until something
calls run_due() or watch().
"""
import time
from datetime import datetime, timedelta, timezone

from croniter import croniter

from agent.db import (
    DB_TIME,
    add_timer,
    cancel_timer as cancel_row,
    claim_due,
    next_run,
    pending_schedule_count,
    pending_timers,
)
from agent.llm import resolve
from agent.utils.logger import get_logger

log = get_logger("schedule")

MAX_SCHEDULES = 10


def local(utc_text):
    """A UTC database time, shown in local time."""
    utc = datetime.strptime(utc_text, DB_TIME).replace(tzinfo=timezone.utc)
    return utc.astimezone().strftime("%a %d %b %H:%M")


def set_followup(prompt, in_minutes=None, at=None, model=None):
    """Once, after in_minutes, or at a local time like '2026-12-12 18:00'."""
    try:
        model = resolve(model)
    except ValueError as error:
        return f"error: {error}"
    if not (prompt or "").strip():
        return "error: prompt is empty"
    try:
        if at:
            due = datetime.fromisoformat(str(at)).astimezone(timezone.utc)
        elif in_minutes is not None:
            due = datetime.now(timezone.utc) + timedelta(minutes=float(in_minutes))
        else:
            return "error: give in_minutes or at"
    except (TypeError, ValueError):
        return "error: that time is not valid. Use in_minutes, or at like '2026-12-12 18:00'."
    if due <= datetime.now(timezone.utc):
        return "error: that time has already passed"
    timer = add_timer(prompt.strip(), due.strftime(DB_TIME), model)
    return f"timer #{timer['id']} set for {local(timer['due_at'])}"


def create_schedule(cron, prompt, model=None):
    """Repeat prompt on a cron schedule in local time."""
    try:
        model = resolve(model)
    except ValueError as error:
        return f"error: {error}"
    if not (prompt or "").strip():
        return "error: prompt is empty"
    cron = (cron or "").strip()
    if not croniter.is_valid(cron):
        return f"error: {cron!r} is not a valid cron expression"
    if pending_schedule_count() >= MAX_SCHEDULES:
        return f"error: already {MAX_SCHEDULES} schedules. Cancel one first (list_timers)."
    timer = add_timer(prompt.strip(), next_run(cron), model, cron=cron)
    return f"schedule #{timer['id']} set ({cron}), first run {local(timer['due_at'])}"


def list_timers():
    rows = pending_timers()
    if not rows:
        return "no timers"
    lines = []
    for timer in rows:
        repeat = f" (repeats: {timer['cron']})" if timer["cron"] else ""
        lines.append(f"#{timer['id']} next {local(timer['due_at'])}{repeat} [{timer['model']}]: {timer['prompt']}")
    return "\n".join(lines)


def cancel_timer(timer_id):
    if cancel_row(timer_id):
        return f"timer #{timer_id} cancelled"
    return f"no pending timer #{timer_id}"


def run_due():
    """Run every job whose time has come. Each result is printed."""
    from agent.turn import run_turn

    for job in claim_due():
        repeat = f", {job['cron']}" if job["cron"] else ""
        log.info("job #%s fired", job["id"])
        text = f"A scheduled job has fired (job #{job['id']}{repeat}): {job['prompt']}"
        try:
            print(run_turn(text, job["model"]))
        except RuntimeError as error:
            log.error("job #%s failed: %s", job["id"], error)


def watch():
    """Stay running and start each job when it is due."""
    log.info("watching")
    while True:
        run_due()
        time.sleep(1)
