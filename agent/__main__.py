"""One turn, or a job that runs later.

    python agent/__main__.py "your message"
    python agent/__main__.py --in 20 "check whether the file is there"
    python agent/__main__.py --at "2026-12-12 18:00" "remind me to send the note"
    python agent/__main__.py --cron "0 8 * * *" "morning summary"
    python agent/__main__.py --list
    python agent/__main__.py --cancel 1
    python agent/__main__.py --watch
    python agent/__main__.py --telegram
"""
import sys
from pathlib import Path

# Running this file directly puts agent/ on the path, so the package import misses.
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.schedule import cancel_timer, create_schedule, list_timers, run_due, run_turn, set_followup, watch
from agent.utils.logger import get_logger

log = get_logger("agent")


def parse(argv):
    opts = {"in": None, "at": None, "cron": None, "model": None,
            "list": False, "cancel": None, "watch": False, "run_due": False,
            "telegram": False}
    words = []
    index = 0
    flags = {"--in": "in", "--at": "at", "--cron": "cron", "--model": "model", "--cancel": "cancel"}
    while index < len(argv):
        arg = argv[index]
        if arg == "--list":
            opts["list"] = True
        elif arg == "--watch":
            opts["watch"] = True
        elif arg == "--telegram":
            opts["telegram"] = True
        elif arg == "--run-due":
            opts["run_due"] = True
        elif arg in flags:
            index += 1
            if index >= len(argv):
                raise SystemExit(f"{arg} needs a value")
            opts[flags[arg]] = argv[index]
        else:
            words.append(arg)
        index += 1
    return opts, " ".join(words).strip()


def main(argv):
    opts, prompt = parse(argv)
    if opts["list"]:
        print(list_timers())
        return
    if opts["cancel"] is not None:
        print(cancel_timer(int(opts["cancel"])))
        return
    if opts["in"] is not None or opts["at"] or opts["cron"]:
        if not prompt:
            raise SystemExit("a scheduled job needs the words of the job after the time")
        if opts["cron"]:
            message = create_schedule(opts["cron"], prompt, opts["model"])
        else:
            message = set_followup(prompt, in_minutes=opts["in"], at=opts["at"], model=opts["model"])
        if message.startswith("error:"):
            log.error("%s", message)
            raise SystemExit(1)
        log.info("%s", message)
        if not opts["watch"]:
            return
    if opts["run_due"]:
        run_due()
        return
    if opts["telegram"]:
        from agent.channels.telegram import serve
        serve()
        return
    if opts["watch"]:
        watch()
        return
    try:
        print(run_turn(prompt or input("Enter your prompt> ")))
    except RuntimeError as error:
        raise SystemExit(str(error)) from error


if __name__ == "__main__":
    main(sys.argv[1:])
