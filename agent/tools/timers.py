"""Timer tools. They save jobs in SQLite."""

SPECS = {
    # "set_followup": (
    #     "Wake yourself later, once. Give in_minutes or at (local time, 'YYYY-MM-DD HH:MM'). "
    #     "The prompt must stand on its own. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
    #     {
    #         "prompt": {"type": "string"},
    #         "in_minutes": {"type": "number"},
    #         "at": {"type": "string"},
    #         "model": {"type": "string"},
    #     },
    #     ["prompt"],
    # ),
    # "create_schedule": (
    #     "Run a prompt on a cron schedule in the person's local time, e.g. '0 8 * * *'. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
    #     {
    #         "cron": {"type": "string"},
    #         "prompt": {"type": "string"},
    #         "model": {"type": "string"},
    #     },
    #     ["cron", "prompt"],
    # ),
    # "list_timers": ("List pending follow-ups and schedules.", {}, []),
    # "cancel_timer": (
    #     "Cancel a follow-up or schedule by id.",
    #     {"timer_id": {"type": "integer"}},
    #     ["timer_id"],
    # ),
}


def tool_set_followup(turn, args):
    from agent.schedule import set_followup

    return set_followup(
        args.get("prompt") or "",
        in_minutes=args.get("in_minutes"),
        at=args.get("at"),
        model=args.get("model") or None,
    )


def tool_create_schedule(turn, args):
    from agent.schedule import create_schedule

    return create_schedule(
        args.get("cron") or "",
        args.get("prompt") or "",
        model=args.get("model") or None,
    )


def tool_list_timers(turn, args):
    from agent.schedule import list_timers

    return list_timers()


def tool_cancel_timer(turn, args):
    from agent.schedule import cancel_timer

    try:
        timer_id = int(args.get("timer_id"))
    except (TypeError, ValueError):
        return "error: timer_id must be a number"
    return cancel_timer(timer_id)


TOOLS = {
    # "set_followup": tool_set_followup,
    # "create_schedule": tool_create_schedule,
    # "list_timers": tool_list_timers,
    # "cancel_timer": tool_cancel_timer,
}
