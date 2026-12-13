"""MCP tools. They call something outside the workspace.

WebSearch and WebFetch talk to the web. The schedule tools talk to the
agent's own timer service in SQLite. None of them read or write `work/`.
"""

import re
import urllib.parse
import urllib.request

SPECS = {
    "WebSearch": (
        "Search the web. Returns titles and links.",
        {"query": {"type": "string"}},
        ["query"],
    ),
    "WebFetch": (
        "Fetch a URL and return its text.",
        {"url": {"type": "string"}},
        ["url"],
    ),
    "set_followup": (
        "Wake yourself later, once. Give in_minutes or at (local time, 'YYYY-MM-DD HH:MM'). "
        "The prompt must stand on its own. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
        {
            "prompt": {"type": "string"},
            "in_minutes": {"type": "number"},
            "at": {"type": "string"},
            "model": {"type": "string"},
        },
        ["prompt"],
    ),
    "create_schedule": (
        "Run a prompt on a cron schedule in the person's local time, e.g. '0 8 * * *'. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
        {
            "cron": {"type": "string"},
            "prompt": {"type": "string"},
            "model": {"type": "string"},
        },
        ["cron", "prompt"],
    ),
    "list_timers": ("List pending follow-ups and schedules.", {}, []),
    "cancel_timer": (
        "Cancel a follow-up or schedule by id.",
        {"timer_id": {"type": "integer"}},
        ["timer_id"],
    ),
}


def tool_web_search(turn, args):
    query = args.get("query") or ""
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            html = response.read(400_000).decode(errors="replace")
    except OSError as error:
        return (
            f"error: search failed ({error}). Use WebFetch on a URL you already know."
        )
    rows = re.findall(
        r'<a[^>]*class="result-link"[^>]*href="(.*?)"[^>]*>(.*?)</a>', html, re.I | re.S
    )
    if not rows:
        text = re.sub(r"<[^>]+>", " ", html)
        text = " ".join(text.split())
        return text[:1500] or "no results"
    lines = []
    for link, title in rows[:8]:
        title = " ".join(re.sub(r"<[^>]+>", " ", title).split())
        lines.append(f"{title}\n{urllib.parse.unquote(link)}")
    return "\n\n".join(lines)


def tool_web_fetch(turn, args):
    url = args.get("url") or ""
    if not url.startswith(("http://", "https://")):
        return "error: url must start with http:// or https://"
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 (compatible; neural-agent)"}
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            raw = response.read(500_000)
            content_type = response.headers.get("Content-Type", "")
    except OSError as error:
        return f"error: fetch failed ({error})"
    text = raw.decode(errors="replace")
    if "html" in content_type or text.lstrip().startswith("<"):
        text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"<[^>]+>", " ", text)
        text = " ".join(text.split())
    return text[:20_000] or "(empty page)"


def tool_set_followup(turn, args):
    from agent.schedule.jobs import set_followup

    return set_followup(
        args.get("prompt") or "",
        in_minutes=args.get("in_minutes"),
        at=args.get("at"),
        model=args.get("model") or None,
    )


def tool_create_schedule(turn, args):
    from agent.schedule.jobs import create_schedule

    return create_schedule(
        args.get("cron") or "",
        args.get("prompt") or "",
        model=args.get("model") or None,
    )


def tool_list_timers(turn, args):
    from agent.schedule.jobs import list_timers

    return list_timers()


def tool_cancel_timer(turn, args):
    from agent.schedule.jobs import cancel_timer

    try:
        timer_id = int(args.get("timer_id"))
    except (TypeError, ValueError):
        return "error: timer_id must be a number"
    return cancel_timer(timer_id)


MCP_TOOLS = {
    "WebSearch": tool_web_search,
    "WebFetch": tool_web_fetch,
    "set_followup": tool_set_followup,
    "create_schedule": tool_create_schedule,
    "list_timers": tool_list_timers,
    "cancel_timer": tool_cancel_timer,
}
