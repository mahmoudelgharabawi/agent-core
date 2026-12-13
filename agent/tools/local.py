"""Tools the model can call, and the rules for which commands and paths are allowed."""
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from agent.config.paths import ASK_COMMANDS, DENY_COMMANDS, HOME, PROMPTS, WORK, tool_env

BASH_TIMEOUT = 120
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def kill_proc(proc):
    if proc.poll() is not None:
        return
    if os.name != "nt":
        try:
            os.killpg(proc.pid, 9)
            return
        except (ProcessLookupError, OSError):
            pass
    proc.kill()


def permission_rules():
    """(deny, ask) command prefixes. `:*` means 'this command and anything after it'."""
    return list(DENY_COMMANDS), list(ASK_COMMANDS)


def command_matches(rule, command):
    if rule.endswith(":*"):
        return command.startswith(rule[:-2].strip())
    return command == rule.strip()


def command_parts(command):
    return [part.strip() for part in re.split(r"\s*(?:&&|\|\||;|\|)\s*", command) if part.strip()]


def classify_bash(command):
    """'allow', 'ask' (the person decides) or 'deny'. with-secrets always asks:
    it acts as the person. Reading the secrets directory never runs."""
    if "/run/agent-secrets" in command.replace("\\", "/"):
        return "deny"
    denies, asks = permission_rules()
    parts = command_parts(command)
    if any(command_matches(rule, part) for part in parts for rule in denies):
        return "deny"
    if "with-secrets" in command:
        return "ask"
    if any(command_matches(rule, part) for part in parts for rule in asks):
        return "ask"
    return "allow"


def parse_disallowed(items):
    """'Edit(/path/**)' -> ('Edit', '/path/**'). A bare name bans the tool."""
    rules = []
    for item in items or []:
        if "(" in item and item.endswith(")"):
            name, pattern = item[:-1].split("(", 1)
            rules.append((name, pattern))
        else:
            rules.append((item, None))
    return rules


def path_match(pattern, path):
    def norm(value):
        value = str(value).replace("\\", "/")
        while "//" in value:
            value = value.replace("//", "/")
        return value.rstrip("/")

    path, pattern = norm(path), norm(pattern)
    if pattern.endswith("/**"):
        root = pattern[:-3]
        return path == root or path.startswith(root + "/")
    return path == pattern


def resolve(file_path):
    raw = Path(file_path or "")
    if not raw.is_absolute():
        raw = WORK / raw
    return raw.resolve()


def is_secret(path):
    return "agent-secrets" in path.parts or "/run/agent-secrets" in str(path).replace("\\", "/")


def write_allowed(path):
    """None if the file may be written, else an error string. Writes stay in
    the working directory, the run directory, or temp. The program isn't in there."""
    if is_secret(path):
        return "error: that file is a secret and can't be written"
    roots = [WORK.resolve(), HOME.resolve(), Path(os.environ.get("TMPDIR", "/tmp")).resolve()]
    if any(path == root or root in path.parents for root in roots):
        return None
    return "error: you can only write files in the working directory"


def skipped(path):
    return any(part in SKIP_DIRS for part in path.parts)


def instructions():
    """prompts/instructions.md, with @file lines replaced by those files."""
    path = PROMPTS / "instructions.md"
    if not path.is_file():
        return ""

    def include(match):
        target = PROMPTS / match.group(1)
        try:
            return target.read_text()
        except OSError:
            return ""

    return re.sub(r"(?m)^@(\S+)\s*$", include, path.read_text())


def skill_text(name=None):
    root = PROMPTS / "skills"
    if name:
        path = root / name / "SKILL.md"
        if not path.is_file():
            return None
        text = path.read_text()
        return text.split("---", 2)[-1].strip() if text.startswith("---") else text
    lines = []
    if root.is_dir():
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
            lines.append(f"- {folder.name}: {description}")
    return "Skills you can open with the Skill tool:\n" + "\n".join(lines) if lines else ""


def task_prompt():
    path = PROMPTS / "task.md"
    text = path.read_text() if path.is_file() else "Do the task fully, then report what you did."
    if text.startswith("---"):
        text = text.split("---", 2)[-1]
    return text.strip()


def build_system(job):
    parts = [job.get("system") or "", instructions()]
    if "Skill" in (job.get("tools") or ""):
        parts.append(skill_text() or "")
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


SPECS = {
    "Bash": ("Run a shell command in the workspace. One command per call. "
             "Use with-secrets NAME -- command to pass one saved key.",
             {"command": {"type": "string"}, "description": {"type": "string", "description": "What this is for, in a few words."}},
             ["command"]),
    "Read": ("Read a text file. Paths are relative to the workspace unless absolute.",
             {"file_path": {"type": "string"}, "offset": {"type": "integer"}, "limit": {"type": "integer"}},
             ["file_path"]),
    "Write": ("Create or overwrite a file in the workspace or your home.",
              {"file_path": {"type": "string"}, "content": {"type": "string"}},
              ["file_path", "content"]),
    "Edit": ("Replace one exact occurrence of old_string with new_string. Read the file first and copy the text exactly.",
             {"file_path": {"type": "string"}, "old_string": {"type": "string"}, "new_string": {"type": "string"}},
             ["file_path", "old_string", "new_string"]),
    "Grep": ("Search files for a regular expression. Returns matching lines.",
             {"pattern": {"type": "string"}, "path": {"type": "string"}},
             ["pattern"]),
    "Glob": ("List files matching a glob, relative to the workspace.",
             {"pattern": {"type": "string"}, "path": {"type": "string"}},
             ["pattern"]),
    "WebSearch": ("Search the web. Returns titles and links.",
                  {"query": {"type": "string"}}, ["query"]),
    "WebFetch": ("Fetch a URL and return its text.",
                 {"url": {"type": "string"}}, ["url"]),
    "Skill": ("Open a skill and return its instructions. Call this before dreaming, committing, using secrets, building sites, or updating.",
              {"name": {"type": "string"}}, ["name"]),
    "Task": ("Hand a self-contained brief to a stronger model. It does not see this chat. "
             "Use it for research, coding, sites and multi-step work.",
             {"prompt": {"type": "string"}, "description": {"type": "string"}},
             ["prompt", "description"]),
    "send_message": ("Send the person a short chat message right now. Your final message is delivered anyway, so don't repeat it.",
                     {"text": {"type": "string"}}, ["text"]),
    "set_followup": ("Wake yourself later, once. Give in_minutes or at (local time, 'YYYY-MM-DD HH:MM'). "
                     "The prompt must stand on its own. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
                     {"prompt": {"type": "string"}, "in_minutes": {"type": "number"},
                      "at": {"type": "string"}, "model": {"type": "string"}},
                     ["prompt"]),
    "create_schedule": ("Run a prompt on a cron schedule in the person's local time, e.g. '0 8 * * *'. model is gemini-3.5-flash unless you pass gemini-3.1-pro-preview.",
                        {"cron": {"type": "string"}, "prompt": {"type": "string"}, "model": {"type": "string"}},
                        ["cron", "prompt"]),
    "list_timers": ("List pending follow-ups and schedules.", {}, []),
    "cancel_timer": ("Cancel a follow-up or schedule by id.",
                     {"timer_id": {"type": "integer"}}, ["timer_id"]),
    "check_for_update": ("Check whether a newer version of the harness is on GitHub.", {}, []),
    "request_update": ("Install the latest harness. Only after the person said yes.", {}, []),
}
HARNESS_TOOLS = ["send_message", "set_followup", "create_schedule", "list_timers",
                 "cancel_timer", "check_for_update", "request_update"]
BY_LOWER = {name.lower(): name for name in SPECS}


def schema(name):
    description, properties, required = SPECS[name]
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required}}}


def canon(name):
    short = (name or "").split("__")[-1]
    return BY_LOWER.get(short.lower(), short)


def call_harness(name, arguments, timeout=360):
    """Run a harness tool (send a message, set a timer, ask approval) over HTTP.
    The runner has no database; the mcp service does."""
    url = os.environ.get("HARNESS_URL", "http://127.0.0.1:8002").rstrip("/") + "/call"
    request = urllib.request.Request(
        url, json.dumps({"name": name, "arguments": arguments}).encode(),
        {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.load(response)
    except urllib.error.HTTPError as error:
        return f"error: harness returned {error.code}: {error.read().decode(errors='replace')[:300]}"
    except OSError as error:
        return f"error: harness unreachable ({error})"
    if isinstance(data, dict) and data.get("error"):
        return f"error: {data['error']}"
    result = data.get("result") if isinstance(data, dict) else data
    return result if isinstance(result, str) else json.dumps(result)


def ask_approval(name, args):
    result = call_harness("approve", {"tool_name": name, "input": args})
    if not isinstance(result, dict):
        return False, result if isinstance(result, str) else "The person couldn't be asked."
    if result.get("behavior") == "allow":
        return True, ""
    return False, result.get("message") or "The person said no."


def tool_bash(turn, args):
    command = args.get("command") or ""
    if not command.strip():
        return "error: command is empty"
    shell = ["powershell", "-NoProfile", "-Command", command] if os.name == "nt" else ["sh", "-c", command]
    proc = subprocess.Popen(
        shell, cwd=WORK, env=tool_env(),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        start_new_session=os.name != "nt")
    turn.procs.append(proc)
    try:
        out, _ = proc.communicate(timeout=BASH_TIMEOUT)
    except subprocess.TimeoutExpired:
        kill_proc(proc)
        return f"error: command timed out after {BASH_TIMEOUT}s"
    text = out or ""
    if len(text) > 30_000:
        text = text[:30_000] + "\n…(truncated)"
    return f"exit {proc.returncode}\n{text}".strip()


def tool_read(turn, args):
    path = resolve(args.get("file_path"))
    if is_secret(path):
        return "error: that file is a secret. Use with-secrets to pass it to a command."
    if not path.is_file():
        return f"error: no such file {path}"
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".gif", ".webp"}:
        return (f"This is an image file ({path.name}, {path.stat().st_size} bytes). "
                "You can't view it; tell the person if you needed to.")
    if path.stat().st_size > 1_000_000 and not args.get("limit"):
        return "error: that file is large. Read it with offset and limit."
    lines = path.read_text(errors="replace").splitlines()
    offset = max(1, int(args.get("offset") or 1))
    limit = int(args.get("limit") or 400)
    chunk = lines[offset - 1:offset - 1 + limit]
    body = "\n".join(f"{offset + i}|{line}" for i, line in enumerate(chunk))
    more = "" if offset - 1 + limit >= len(lines) else f"\n…({len(lines) - offset + 1 - limit} more lines)"
    return (body or "(empty)") + more


def tool_write(turn, args):
    path = resolve(args.get("file_path"))
    problem = write_allowed(path)
    if problem:
        return problem
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(args.get("content") or "")
    return f"wrote {path}"


def apply_edit(text, old, new):
    if not old:
        return None, "error: old_string is empty"
    count = text.count(old)
    if count == 0:
        return None, "error: old_string was not found. Read the file and copy the exact text."
    if count > 1:
        return None, f"error: old_string matched {count} times. Include more surrounding lines so it matches once."
    return text.replace(old, new, 1), "edited"


def tool_edit(turn, args):
    path = resolve(args.get("file_path"))
    problem = write_allowed(path)
    if problem:
        return problem
    if not path.is_file():
        return f"error: no such file {path}"
    updated, status = apply_edit(path.read_text(), args.get("old_string", ""), args.get("new_string", ""))
    if updated is None:
        return status
    path.write_text(updated)
    return status


def tool_grep(turn, args):
    pattern = args.get("pattern") or ""
    try:
        regex = re.compile(pattern)
    except re.error as error:
        return f"error: invalid pattern ({error})"
    root = resolve(args["path"]) if args.get("path") else WORK
    files = [root] if root.is_file() else [
        path for path in root.rglob("*") if path.is_file() and not skipped(path)]
    hits = []
    for file in files:
        try:
            if file.stat().st_size > 1_000_000:
                continue
            lines = file.read_text(errors="ignore").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, 1):
            if regex.search(line):
                hits.append(f"{file}:{number}:{line[:200]}")
                if len(hits) >= 40:
                    return "\n".join(hits) + "\n…(more matches)"
    return "\n".join(hits) or "no matches"


def tool_glob(turn, args):
    root = resolve(args["path"]) if args.get("path") else WORK
    pattern = args.get("pattern") or "*"
    matches = []
    for path in root.glob(pattern):
        if skipped(path):
            continue
        matches.append(str(path.relative_to(root)) if path.is_relative_to(root) else str(path))
        if len(matches) >= 100:
            break
    return "\n".join(matches) or "no files"


def tool_web_search(turn, args):
    query = args.get("query") or ""
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            html = response.read(400_000).decode(errors="replace")
    except OSError as error:
        return f"error: search failed ({error}). Use WebFetch on a URL you already know."
    rows = re.findall(r'<a[^>]*class="result-link"[^>]*href="(.*?)"[^>]*>(.*?)</a>', html, re.I | re.S)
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
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; neural-agent)"})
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


def tool_skill(turn, args):
    name = (args.get("name") or "").strip().strip("/")
    text = skill_text(name)
    if text is None:
        return "error: unknown skill. " + (skill_text() or "none are installed")
    return text


def tool_task(turn, args):
    if turn.nested:
        return "error: a task can't start another task"
    brief = args.get("prompt") or ""
    if not brief.strip():
        return "error: prompt is empty"
    description = (args.get("description") or brief).strip()[:120]
    child = turn.spawn(description)
    try:
        text = child.respond([brief])
    finally:
        child.finish_task()
    return text or child.error or "error: the task didn't finish"


def tool_set_followup(turn, args):
    from agent.schedule.jobs import set_followup
    return set_followup(args.get("prompt") or "", in_minutes=args.get("in_minutes"),
                        at=args.get("at"), model=args.get("model") or None)


def tool_create_schedule(turn, args):
    from agent.schedule.jobs import create_schedule
    return create_schedule(args.get("cron") or "", args.get("prompt") or "",
                           model=args.get("model") or None)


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


LOCAL = {
    "Bash": tool_bash, "Read": tool_read, "Write": tool_write, "Edit": tool_edit,
    "Grep": tool_grep, "Glob": tool_glob, "WebSearch": tool_web_search,
    "WebFetch": tool_web_fetch, "Skill": tool_skill, "Task": tool_task,
    "set_followup": tool_set_followup, "create_schedule": tool_create_schedule,
    "list_timers": tool_list_timers, "cancel_timer": tool_cancel_timer,
}
