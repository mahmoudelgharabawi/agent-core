"""Which files a turn may touch, and which shell commands it may run."""

import os
import re
from pathlib import Path

from agent.config import ASK_COMMANDS, DENY_COMMANDS, RUN, WORK

BASH_TIMEOUT = 120
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv"}


def kill_proc(proc):
    if proc.poll() is not None:
        return
    proc.kill()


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
    parts = command_parts(command)
    if any(command_matches(rule, part) for part in parts for rule in DENY_COMMANDS):
        return "deny"
    if "with-secrets" in command:
        return "ask"
    if any(command_matches(rule, part) for part in parts for rule in ASK_COMMANDS):
        return "ask"
    return "allow"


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
        RUN.resolve(),
        Path(os.environ.get("TMPDIR", "/tmp")).resolve(),
    ]
    if any(path == root or root in path.parents for root in roots):
        return None
    return "error: you can only write files in the working directory"


def skipped(path):
    return any(part in SKIP_DIRS for part in path.parts)
