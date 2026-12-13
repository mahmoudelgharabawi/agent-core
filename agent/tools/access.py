"""Path and command rules shared by the normal tools and the turn."""

import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

from agent.config.paths import ASK_COMMANDS, DENY_COMMANDS, HOME, PROMPTS, ROOT, WORK

# A variable already set in the process wins over .env.
load_dotenv(ROOT / ".env")

BASH_TIMEOUT = 120
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def kill_proc(proc):
    if proc.poll() is not None:
        return
    proc.kill()


def permission_rules():
    """(deny, ask) command prefixes. `:*` means 'this command and anything after it'."""
    return list(DENY_COMMANDS), list(ASK_COMMANDS)


def command_matches(rule, command):
    if rule.endswith(":*"):
        return command.startswith(rule[:-2].strip())
    return command == rule.strip()


def command_parts(command):
    return [
        part.strip()
        for part in re.split(r"\s*(?:&&|\|\||;|\|)\s*", command)
        if part.strip()
    ]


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
    return "agent-secrets" in path.parts or "/run/agent-secrets" in str(path).replace(
        "\\", "/"
    )


def write_allowed(path):
    """None if the file may be written, else an error string. Writes stay in
    the working directory, the run directory, or temp. The program isn't in there."""
    if is_secret(path):
        return "error: that file is a secret and can't be written"
    roots = [
        WORK.resolve(),
        HOME.resolve(),
        Path(os.environ.get("TMPDIR", "/tmp")).resolve(),
    ]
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
    return (
        "Skills you can open with the Skill tool:\n" + "\n".join(lines) if lines else ""
    )


def task_prompt():
    path = PROMPTS / "task.md"
    text = (
        path.read_text()
        if path.is_file()
        else "Do the task fully, then report what you did."
    )
    if text.startswith("---"):
        text = text.split("---", 2)[-1]
    return text.strip()


def build_system(job):
    parts = [job.get("system") or "", instructions()]
    if "Skill" in (job.get("tools") or ""):
        parts.append(skill_text() or "")
    return "\n\n".join(part.strip() for part in parts if part and part.strip())


def call_harness(name, arguments, timeout=360):
    """Ask the harness over HTTP. Used when a command needs the person's approval."""
    url = os.environ.get("HARNESS_URL", "http://127.0.0.1:8002").rstrip("/") + "/call"
    request = urllib.request.Request(
        url,
        json.dumps({"name": name, "arguments": arguments}).encode(),
        {"Content-Type": "application/json"},
    )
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
        return False, (
            result if isinstance(result, str) else "The person couldn't be asked."
        )
    if result.get("behavior") == "allow":
        return True, ""
    return False, result.get("message") or "The person said no."
