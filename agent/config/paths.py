"""Where things live.

`prompts/` is text we give the model. `work/` is the directory a turn reads,
writes, and runs commands in. `run/` holds the SQLite file. Both are created
on the first turn and are not part of the program.
"""

import os
from pathlib import Path

ROOT = Path(__file__).parents[2]
PROMPTS = ROOT / "prompts"
WORK = ROOT / "work"
HOME = ROOT / "run"

DENY_COMMANDS = ("git reset:*", "git rebase:*", "git commit --amend:*")
ASK_COMMANDS = ("git push:*",)


def tool_env():
    """Environment for a command the model runs. The API key stays out of it."""
    keep = (
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SystemRoot",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
    )
    env = {key: os.environ[key] for key in keep if os.environ.get(key)}
    env.update(
        {
            "HOME": str(HOME),
            "LANG": os.environ.get("LANG", "en_US.UTF-8"),
            "TZ": os.environ.get("TZ", "UTC"),
        }
    )
    return env


def prepare():
    """Create the two runtime directories. Nothing is committed there."""
    WORK.mkdir(parents=True, exist_ok=True)
    HOME.mkdir(parents=True, exist_ok=True)
