"""A chat, one turn, or a job that runs later.

python -m agent
python -m agent "your message"
python -m agent --in 20 "check whether the file is there"
python -m agent --at "2026-12-12 18:00" "remind me to send the note"
python -m agent --cron "0 8 * * *" "morning summary"
python -m agent --list
python -m agent --cancel 1
python -m agent --watch
python -m agent --telegram
"""

import argparse
import sys
from pathlib import Path

# Running this file directly puts agent/ on the path, so the package import misses.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.utils.logger import get_logger
from agent.schedule import (
    cancel_timer,
    create_schedule,
    list_timers,
    run_due,
    set_followup,
    watch,
)
from agent.turn import run_turn

log = get_logger("agent")


def parse(argv):
    parser = argparse.ArgumentParser(
        description="Chat with the agent, run one turn, or schedule a job."
    )
    parser.add_argument(
        "prompt", nargs="*", help="the message, or the words of a scheduled job"
    )
    parser.add_argument(
        "--in",
        dest="in_minutes",
        metavar="MINUTES",
        help="run once, after this many minutes",
    )
    parser.add_argument("--at", help="run once at a local time, YYYY-MM-DD HH:MM")
    parser.add_argument("--cron", help="repeat on a cron schedule, in local time")
    parser.add_argument("--model", help="Gemini model id for this turn or job")
    parser.add_argument("--list", action="store_true", help="show waiting jobs")
    parser.add_argument("--cancel", type=int, metavar="ID", help="stop a waiting job")
    parser.add_argument(
        "--watch", action="store_true", help="stay open and run jobs when they are due"
    )
    parser.add_argument(
        "--run-due",
        action="store_true",
        help="run jobs that are already due, then exit",
    )
    parser.add_argument(
        "--telegram", action="store_true", help="answer Telegram messages"
    )
    return parser.parse_args(argv)


def main(argv):
    opts = parse(argv)
    prompt = " ".join(opts.prompt).strip()
    if opts.list:
        print(list_timers())
        return
    if opts.cancel is not None:
        print(cancel_timer(opts.cancel))
        return
    if opts.in_minutes is not None or opts.at or opts.cron:
        if not prompt:
            raise SystemExit(
                "a scheduled job needs the words of the job after the time"
            )
        if opts.cron:
            message = create_schedule(opts.cron, prompt, opts.model)
        else:
            message = set_followup(
                prompt, in_minutes=opts.in_minutes, at=opts.at, model=opts.model
            )
        if message.startswith("error:"):
            log.error("%s", message)
            raise SystemExit(1)
        log.info("%s", message)
        if not opts.watch:
            return
    if opts.run_due:
        run_due()
        return
    if opts.telegram:
        from agent.channels.telegram import serve

        serve()
        return
    if opts.watch:
        watch()
        return
    if prompt:
        try:
            print(run_turn(prompt, opts.model))
        except RuntimeError as error:
            raise SystemExit(str(error)) from error
        return
    chat(opts.model)


def chat(model=None):
    """Keep asking until the person leaves. Follow-ups stay in one session."""
    session_id = None
    while True:
        try:
            prompt = input("Enter your prompt> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not prompt:
            continue
        if prompt.lower() in {"exit", "quit"}:
            return
        outcome = {}
        try:
            print(run_turn(prompt, model, session_id=session_id, outcome=outcome))
        except RuntimeError as error:
            log.error("%s", error)
            continue
        session_id = outcome.get("session_id") or session_id


if __name__ == "__main__":
    main(sys.argv[1:])
