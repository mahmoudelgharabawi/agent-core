"""The model call. LangChain talks to Gemini; the turn stays in loop.py.

Everyday chat uses gemini-3.5-flash. Heavy work uses gemini-3.1-pro-preview.
The middleware chooses gemini-3.5-flash-lite when a free-tier daily quota is
finished. The names live in .env (LLM_API_KEY, LLM_MODEL_FAST, LLM_MODEL_HEAVY,
LLM_MODEL_BACKUP).
The key is a Gemini API key from https://aistudio.google.com/apikey.

Gemini requires the original assistant message, including its thought signature,
to be sent back with the tool result. That copy is kept on the message as `_lc`
and restored here. Rebuilding the message by hand makes the next call fail.
"""

import json
import os

from dotenv import load_dotenv
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    messages_from_dict,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from agent.config.paths import ROOT

FAST_MODEL = "gemini-3.5-flash"
HEAVY_MODEL = "gemini-3.1-pro-preview"
BACKUP_MODEL = "gemini-3.5-flash-lite"
_clients = {}


def config():
    """The model settings. A variable already in the environment wins over .env."""
    load_dotenv(ROOT / ".env")

    def pick(name, default=""):
        return os.environ.get(name) or default

    return {
        "api_key": pick("LLM_API_KEY")
        or pick("GOOGLE_API_KEY")
        or pick("GEMINI_API_KEY"),
        "fast": pick("LLM_MODEL_FAST", pick("LLM_MODEL", FAST_MODEL)),
        "heavy": pick("LLM_MODEL_HEAVY", pick("LLM_MODEL", HEAVY_MODEL)),
        "backup": pick("LLM_MODEL_BACKUP", BACKUP_MODEL),
    }


def resolve(name):
    """A Gemini model id. Empty selects the fast model from .env."""
    if not name:
        return config()["fast"]
    return name


def client(model_name, api_key):
    slot = (model_name, api_key)
    if slot not in _clients:
        _clients[slot] = ChatGoogleGenerativeAI(
            model=model_name, api_key=api_key, temperature=0.2
        )
    return _clients[slot]


def _text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            part.get("text", "")
            for part in content
            if isinstance(part, dict) and part.get("type", "text") == "text"
        )
    return ""


def to_lc_messages(messages):
    """History dicts -> LangChain messages. An assistant turn with `_lc` is
    restored whole, so Gemini still has its thought signature."""
    converted = []
    for message in messages:
        if message.get("_lc"):
            converted.extend(messages_from_dict([message["_lc"]]))
            continue
        role, content = message.get("role"), message.get("content") or ""
        if role == "system":
            converted.append(SystemMessage(content))
        elif role == "user":
            converted.append(HumanMessage(content))
        elif role == "tool":
            converted.append(
                ToolMessage(
                    content=content, tool_call_id=message.get("tool_call_id") or ""
                )
            )
        elif role == "assistant":
            calls = []
            for call in message.get("tool_calls") or []:
                function = call.get("function") or {}
                raw = function.get("arguments") or "{}"
                try:
                    args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
                except json.JSONDecodeError:
                    args = {}
                calls.append(
                    {
                        "name": function.get("name") or call.get("name"),
                        "args": args,
                        "id": call.get("id") or "",
                        "type": "tool_call",
                    }
                )
            converted.append(AIMessage(content=content, tool_calls=calls))
    return converted


def free_tier_exhausted(error):
    """True when Google rejected the call because the free daily quota is used up."""
    text = str(error).lower()
    return "resource_exhausted" in text and ("free_tier" in text or "free tier" in text)
