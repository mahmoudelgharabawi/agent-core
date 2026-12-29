"""File, shell, skill, and Task tools. They work in `work/`."""

import os
import re
import subprocess

from agent.config import WORK, tool_env
from agent.prompts import skill_text
from agent.tools.rules import (
    BASH_TIMEOUT,
    is_secret,
    kill_proc,
    resolve,
    skipped,
    write_allowed,
)

SPECS = {
    # "Bash": (
    #     "Run a shell command in the workspace. One command per call. "
    #     "Use with-secrets NAME -- command to pass one saved key.",
    #     {
    #         "command": {"type": "string"},
    #         "description": {
    #             "type": "string",
    #             "description": "What this is for, in a few words.",
    #         },
    #     },
    #     ["command"],
    # ),
    # "Read": (
    #     "Read a text file. Paths are relative to the workspace unless absolute.",
    #     {
    #         "file_path": {"type": "string"},
    #         "offset": {"type": "integer"},
    #         "limit": {"type": "integer"},
    #     },
    #     ["file_path"],
    # ),
    # "Write": (
    #     "Create or overwrite a file in the workspace or your home.",
    #     {"file_path": {"type": "string"}, "content": {"type": "string"}},
    #     ["file_path", "content"],
    # ),
    # "Edit": (
    #     "Replace one exact occurrence of old_string with new_string. Read the file first and copy the text exactly.",
    #     {
    #         "file_path": {"type": "string"},
    #         "old_string": {"type": "string"},
    #         "new_string": {"type": "string"},
    #     },
    #     ["file_path", "old_string", "new_string"],
    # ),
    # "Grep": (
    #     "Search files for a regular expression. Returns matching lines.",
    #     {"pattern": {"type": "string"}, "path": {"type": "string"}},
    #     ["pattern"],
    # ),
    # "Glob": (
    #     "List files matching a glob, relative to the workspace.",
    #     {"pattern": {"type": "string"}, "path": {"type": "string"}},
    #     ["pattern"],
    # ),
    # "Skill": (
    #     "Open a skill and return its instructions.",
    #     {"name": {"type": "string"}},
    #     ["name"],
    # ),
    # "Task": (
    #     "Hand a self-contained brief to the heavy model. It does not see this chat. "
    #     "Use it for research, coding, and multi-step work.",
    #     {"prompt": {"type": "string"}, "description": {"type": "string"}},
    #     ["prompt", "description"],
    # ),
}


def tool_bash(turn, args):
    command = args.get("command") or ""
    if not command.strip():
        return "error: command is empty"
    shell = (
        ["powershell", "-NoProfile", "-Command", command]
        if os.name == "nt"
        else ["sh", "-c", command]
    )
    proc = subprocess.Popen(
        shell,
        cwd=WORK,
        env=tool_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=os.name != "nt",
    )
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
        return (
            f"This is an image file ({path.name}, {path.stat().st_size} bytes). "
            "You can't view it; tell the person if you needed to."
        )
    if path.stat().st_size > 1_000_000 and not args.get("limit"):
        return "error: that file is large. Read it with offset and limit."
    lines = path.read_text(errors="replace").splitlines()
    offset = max(1, int(args.get("offset") or 1))
    limit = int(args.get("limit") or 400)
    chunk = lines[offset - 1 : offset - 1 + limit]
    body = "\n".join(f"{offset + i}|{line}" for i, line in enumerate(chunk))
    more = (
        ""
        if offset - 1 + limit >= len(lines)
        else f"\n…({len(lines) - offset + 1 - limit} more lines)"
    )
    return (body or "(empty)") + more


def apply_edit(text, old, new):
    if not old:
        return None, "error: old_string is empty"
    count = text.count(old)
    if count == 0:
        return (
            None,
            "error: old_string was not found. Read the file and copy the exact text.",
        )
    if count > 1:
        return (
            None,
            f"error: old_string matched {count} times. Include more surrounding lines so it matches once.",
        )
    return text.replace(old, new, 1), "edited"


def tool_write(turn, args):
    path = resolve(args.get("file_path"))
    problem = write_allowed(path)
    if problem:
        return problem
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(args.get("content") or "")
    return f"wrote {path}"


def tool_edit(turn, args):
    path = resolve(args.get("file_path"))
    problem = write_allowed(path)
    if problem:
        return problem
    if not path.is_file():
        return f"error: no such file {path}"
    updated, status = apply_edit(
        path.read_text(), args.get("old_string", ""), args.get("new_string", "")
    )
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
    files = (
        [root]
        if root.is_file()
        else [path for path in root.rglob("*") if path.is_file() and not skipped(path)]
    )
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
        matches.append(
            str(path.relative_to(root)) if path.is_relative_to(root) else str(path)
        )
        if len(matches) >= 100:
            break
    return "\n".join(matches) or "no files"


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
        text = child.run(brief)
    finally:
        child.finish_task()
    return text or child.error or "error: the task didn't finish"


TOOLS = {
    # "Bash": tool_bash,
    # "Read": tool_read,
    # "Write": tool_write,
    # "Edit": tool_edit,
    # "Grep": tool_grep,
    # "Glob": tool_glob,
    # "Skill": tool_skill,
    # "Task": tool_task,
}
