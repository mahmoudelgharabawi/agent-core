"""Talk to Gemini, and pick which model a call uses.

Everyday chat uses gemini-3.5-flash. Heavy work uses gemini-3.1-pro-preview.
When Google says that model's free-tier daily quota is finished, the same call
is retried on gemini-3.5-flash-lite. The names live in .env (LLM_API_KEY,
LLM_MODEL_FAST, LLM_MODEL_HEAVY, LLM_MODEL_BACKUP).
The key is a Gemini API key from https://aistudio.google.com/apikey.

Gemini requires the original assistant message, including its thought signature,
to be sent back with the tool result. That copy is kept on the message as `_lc`
and restored here. Rebuilding the message by hand makes the next call fail.
"""

import asyncio
import json
import os
import time

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    messages_from_dict,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from agent.config import load_env
from agent.utils.logger import get_logger

log = get_logger("agent")

FAST_MODEL = "gemini-3.5-flash"
HEAVY_MODEL = "gemini-3.1-pro-preview"
BACKUP_MODEL = "gemini-3.5-flash-lite"
_clients = {}
_exhausted = set()


def config():
    """The model settings. A variable already in the environment wins over .env."""
    load_env()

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


def text_of(content):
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


def _name(model):
    return getattr(model, "model", None) or getattr(model, "model_name", "")


def _busy(error):
    """Google asked us to try the same model again in a moment."""
    text = str(error).lower()
    return "unavailable" in text or " 503" in text or text.startswith("503")


class ModelChoice(AgentMiddleware):
    """Passed to create_agent. Picks light, heavy, or backup before each call.

    A normal turn uses the light model. A task uses the heavy model. When that
    model's free-tier daily quota is finished, the call is retried on the backup
    model. A temporary 503 is retried on the same model.
    """

    def __init__(self, turn):
        super().__init__()
        self.turn = turn

    def _pick(self):
        cfg = config()
        light, heavy, backup = cfg["fast"], cfg["heavy"], cfg["backup"]
        if self.turn.nested:
            picked = heavy
        else:
            requested = (self.turn.job.get("model") or "").strip()
            if not requested or requested == light:
                picked = light
            elif requested == heavy:
                picked = heavy
            else:
                picked = requested
        if picked in _exhausted and backup and backup != picked:
            return backup
        return picked

    def _client(self, name):
        cfg = config()
        if not cfg["api_key"]:
            raise RuntimeError("No LLM_API_KEY. Put a Gemini API key in .env.")
        return client(name, cfg["api_key"])

    def _fallback(self, picked, error):
        backup = config()["backup"]
        if not backup or backup == picked or not free_tier_exhausted(error):
            raise error
        if picked not in _exhausted:
            _exhausted.add(picked)
            log.warning("free tier finished for %s, using %s", picked, backup)
        fallback = self._client(backup)
        self.turn.model = _name(fallback) or backup
        return fallback, backup

    def _call(self, request, handler, chosen, name):
        delay = 2
        for attempt in range(3):
            try:
                return handler(request.override(model=chosen))
            except Exception as error:
                if not _busy(error) or attempt == 2:
                    raise
                log.warning("%s is busy, retrying in %ss", name, delay)
                time.sleep(delay)
                delay *= 2

    def _run(self, request, handler):
        picked = self._pick()
        chosen = self._client(picked)
        self.turn.model = _name(chosen) or picked
        try:
            return self._call(request, handler, chosen, picked)
        except Exception as error:
            fallback, backup = self._fallback(picked, error)
            return self._call(request, handler, fallback, backup)

    def wrap_model_call(self, request, handler):
        return self._run(request, handler)

    async def _acall(self, request, handler, chosen, name):
        delay = 2
        for attempt in range(3):
            try:
                return await handler(request.override(model=chosen))
            except Exception as error:
                if not _busy(error) or attempt == 2:
                    raise
                log.warning("%s is busy, retrying in %ss", name, delay)
                await asyncio.sleep(delay)
                delay *= 2

    async def awrap_model_call(self, request, handler):
        picked = self._pick()
        chosen = self._client(picked)
        self.turn.model = _name(chosen) or picked
        try:
            return await self._acall(request, handler, chosen, picked)
        except Exception as error:
            fallback, backup = self._fallback(picked, error)
            return await self._acall(request, handler, fallback, backup)


class ToolLog(AgentMiddleware):
    def wrap_tool_call(self, request, handler):
        call = request.tool_call
        args = call.get("args") or {}
        detail = (
            args.get("query")
            or args.get("url")
            or args.get("format")
            or args.get("command")
            or args.get("file_path")
            or ""
        )
        if call["name"] != "AgentReply":
            log.info("%s %s", call["name"], str(detail)[:80])
        return handler(request)
