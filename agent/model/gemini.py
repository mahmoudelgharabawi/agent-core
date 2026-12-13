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
    message_to_dict,
    messages_from_dict,
)
from langchain_google_genai import ChatGoogleGenerativeAI

from agent.config.paths import ROOT

FAST_MODEL = "gemini-3.5-flash"
HEAVY_MODEL = "gemini-3.1-pro-preview"
BACKUP_MODEL = "gemini-3.5-flash-lite"
_clients = {}


class FreeTierExhausted(RuntimeError):
    """The model's free daily quota is used up. Middleware picks the backup."""

    def __init__(self, model, cause):
        self.model = model
        super().__init__(f"Gemini request failed: {cause}")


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


def _usage(message):
    raw = message.usage_metadata or {}
    details = (
        raw.get("input_token_details")
        if isinstance(raw.get("input_token_details"), dict)
        else {}
    )
    return {
        "input_tokens": raw.get("input_tokens") or 0,
        "output_tokens": raw.get("output_tokens") or 0,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": details.get("cache_read") or 0,
    }


def view_of(message):
    """The assistant message in the shape the loop already reads, plus `_lc`,
    the LangChain message to send back on the next step."""
    calls = []
    for call in message.tool_calls or []:
        calls.append(
            {
                "id": call.get("id") or "",
                "type": "function",
                "function": {
                    "name": call.get("name"),
                    "arguments": json.dumps(call.get("args") or {}),
                },
            }
        )
    viewed = {
        "role": "assistant",
        "content": _text(message.content),
        "_lc": message_to_dict(message),
    }
    if calls:
        viewed["tool_calls"] = calls
    return viewed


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


def _gemini_tools(tools):
    """Our tool list is OpenAI-shaped. Gemini's binder wants the name at the top."""
    flat = []
    for tool in tools:
        function = tool.get("function") or tool
        flat.append(
            {
                "type": "function",
                "name": function["name"],
                "description": function.get("description") or function["name"],
                "parameters": function.get("parameters")
                or {"type": "object", "properties": {}},
            }
        )
    return flat


def _free_tier_exhausted(error):
    """True when Google rejected the call because the free daily quota is used up."""
    text = str(error).lower()
    return "resource_exhausted" in text and ("free_tier" in text or "free tier" in text)


def complete(
    messages,
    tools,
    model,
    *,
    api_key=None,
    base_url=None,
    timeout=180,
    tool_choice=None,
):
    """One Gemini call through LangChain. Returns (message, usage).

    `base_url` is accepted and ignored: Gemini doesn't use an OpenAI base URL.
    `message` matches the loop's old shape, and carries `_lc` for the next step.
    """
    del base_url  # Gemini is called directly, not through an OpenAI-compatible URL
    cfg = config()
    key = cfg["api_key"] if api_key is None else api_key
    if not key:
        raise RuntimeError("No LLM_API_KEY. Put a Gemini API key in .env.")
    model_name = resolve(model) if api_key is None else model
    chat = client(model_name, key)
    if tools:
        chat = chat.bind_tools(_gemini_tools(tools), tool_choice=tool_choice)
    try:
        reply = chat.invoke(to_lc_messages(messages), timeout=timeout)
    except Exception as error:
        if _free_tier_exhausted(error):
            raise FreeTierExhausted(model_name, error) from error
        raise RuntimeError(f"Gemini request failed: {error}") from error
    return view_of(reply), _usage(reply)


def check(api_key, model):
    """Does this key and model work, and can it call a tool? Returns (ok, error)."""
    if not (api_key or "").strip():
        return False, "Paste a Gemini API key from https://aistudio.google.com/apikey."
    tools = [
        {
            "type": "function",
            "function": {
                "name": "ping",
                "description": "Confirm you can call a tool.",
                "parameters": {"type": "object", "properties": {}, "required": []},
            },
        }
    ]
    try:
        message, _ = complete(
            [{"role": "user", "content": "Call the ping tool now."}],
            tools,
            model,
            api_key=api_key,
            timeout=45,
            tool_choice="ping",
        )
    except RuntimeError as error:
        return False, str(error)
    if not message.get("tool_calls"):
        return (
            False,
            "The model answered in text and didn't call a tool. Pick a Gemini model that supports tool calling.",
        )
    return True, ""
