"""The tool catalog. Normal tools stay on this machine. MCP tools call outside it."""

from agent.tools.access import (
    ask_approval,
    build_system,
    classify_bash,
    is_secret,
    kill_proc,
    parse_disallowed,
    path_match,
    resolve,
    task_prompt,
)
from agent.tools.mcp import MCP_TOOLS, SPECS as MCP_SPECS
from agent.tools.normal import NORMAL_TOOLS, SPECS as NORMAL_SPECS

SPECS = {**NORMAL_SPECS, **MCP_SPECS}
BY_LOWER = {name.lower(): name for name in SPECS}


def schema(name):
    description, properties, required = SPECS[name]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def canon(name):
    short = (name or "").split("__")[-1]
    return BY_LOWER.get(short.lower(), short)


__all__ = [
    "MCP_TOOLS",
    "NORMAL_TOOLS",
    "SPECS",
    "ask_approval",
    "build_system",
    "canon",
    "classify_bash",
    "is_secret",
    "kill_proc",
    "parse_disallowed",
    "path_match",
    "resolve",
    "schema",
    "task_prompt",
]
