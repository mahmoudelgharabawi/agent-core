"""One conversation with the model.

`run_turn` is the entry used by the CLI, the chat site, Telegram, and timers.
`Turn` loads history, builds the LangChain agent, runs until the model answers
in text, then saves the session.
"""

import json
import secrets

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.messages import (
    AIMessage,
    SystemMessage,
    ToolMessage,
    message_to_dict,
)
from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from agent import db, llm
from agent.config import prepare
from agent.prompts import DEFAULT_TOOLS, assistant_prompt, build_system, task_prompt
from agent.tools import LANGCHAIN_TOOLS, SPECS, TOOLS
from agent.tools.rules import classify_bash, is_secret, kill_proc, resolve
from agent.turn.reply import AgentReply
from agent.utils.logger import get_logger

log = get_logger("agent")

TYPES = {"string": str, "integer": int, "number": float}
TOOL_OUTPUT = 12_000


class Turn:
    """One conversation with the model. A Task starts a nested turn."""

    def __init__(self, job, *, nested=False, parent=None):
        self.job = job
        self.nested = nested
        self.parent = parent
        self.procs = []
        self.kids = []
        self.error = None
        cfg = llm.config()
        requested = (job.get("model") or "").strip()
        self.model = cfg["heavy"] if nested else (requested or cfg["fast"])
        names = [
            part.strip() for part in (job.get("tools") or "").split(",") if part.strip()
        ]
        self.tool_names = [
            name for name in names if name in SPECS or name in LANGCHAIN_TOOLS
        ]
        self.system = build_system(job)
        self.messages = []
        self.session_id = None
        self.task_meta = None
        self.reply = None

    def kill(self):
        for kid in self.kids:
            kid.kill()
        for proc in self.procs:
            kill_proc(proc)

    def open_session(self):
        requested = self.job.get("session_id")
        if requested:
            messages = db.load_messages(requested)
            if messages is None:
                raise RuntimeError("No conversation found for that session.")
            self.messages = messages
            self.session_id = requested
            return
        self.session_id = secrets.token_hex(8)
        self.messages = []

    def save(self):
        if self.session_id:
            db.save_messages(self.session_id, self.messages, self.model)

    def add_user(self, text):
        text = (text or "").strip()
        if not text:
            return
        self.messages.append({"role": "user", "content": text})
        if not self.nested:
            db.append_transcript(self.session_id, "person", text)

    def permit(self, name, args):
        path = ""
        if args.get("file_path") or args.get("path"):
            path = str(resolve(args.get("file_path") or args.get("path")))
        if name == "Bash":
            return classify_bash(args.get("command") or "")
        if path and is_secret(resolve(path)):
            return "deny"
        return "allow"

    def execute(self, call):
        name, args = call["name"], call["arguments"]
        if args is None:
            return "error: tool arguments were not valid JSON"
        if name not in self.tool_names:
            return f"error: no tool {name}"
        decision = self.permit(name, args)
        detail = (
            args.get("command")
            or args.get("file_path")
            or args.get("query")
            or args.get("url")
            or args.get("name")
            or args.get("prompt")
            or args.get("cron")
            or ""
        )
        log.info("%s %s", name, str(detail)[:80])
        if decision == "deny":
            return "error: that isn't allowed. Don't try another way; tell the person."
        if decision == "ask":
            return "error: that needs the person's approval, and this chat can't ask."
        if name not in TOOLS:
            return f"error: no tool {name}"
        try:
            return TOOLS[name](self, args)
        except Exception as error:
            return f"error: {error}"

    def spawn(self, description):
        task_id = secrets.token_hex(4)
        db.start_task(self.session_id, task_id, description)
        tools = ",".join(name for name in self.tool_names if name != "Task")
        heavy = llm.config()["heavy"]
        child = Turn(
            {
                "model": heavy,
                "tools": tools,
                "system": task_prompt(),
                "workspace": True,
            },
            nested=True,
            parent=self,
        )
        child.task_meta = task_id
        child.open_session()
        self.kids.append(child)
        log.info("task %r on %s", description, heavy)
        return child

    def finish_task(self):
        if self.task_meta:
            db.finish_task(self.task_meta)

    def _stored(self, message):
        if isinstance(message, ToolMessage):
            content = (
                message.content
                if isinstance(message.content, str)
                else llm.text_of(message.content)
            )
            return {
                "role": "tool",
                "content": content,
                "tool_call_id": message.tool_call_id,
                "_lc": message_to_dict(message),
            }
        if isinstance(message, AIMessage):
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
            stored = {
                "role": "assistant",
                "content": llm.text_of(message.content),
                "_lc": message_to_dict(message),
            }
            if calls:
                stored["tool_calls"] = calls
            return stored
        return {
            "role": "user",
            "content": llm.text_of(message.content),
            "_lc": message_to_dict(message),
        }

    def run(self, prompt):
        """Run the agent until it answers. Returns the reply text."""
        self.open_session()
        log.info("session %s model %s", self.session_id, llm.resolve(self.model))
        self.add_user(prompt)
        prior = llm.to_lc_messages(self.messages)
        try:
            result = build(self).invoke(
                {"messages": prior},
                config={"recursion_limit": 80},
            )
        except Exception as error:
            self.error = str(error)
            raise RuntimeError(str(error)) from error
        self.messages = [
            self._stored(message)
            for message in result["messages"]
            if not isinstance(message, SystemMessage)
        ]
        self.reply = result["structured_response"]
        if not isinstance(self.reply, AgentReply):
            self.reply = AgentReply.model_validate(self.reply)
        reply = self.reply.answer.strip() or "I don't have anything to add."
        self.save()
        if not self.nested:
            db.append_transcript(self.session_id, "agent", reply)
        return reply


def _args_model(name):
    _description, properties, required = SPECS[name]
    fields = {}
    for key, spec in properties.items():
        kind = TYPES.get(spec.get("type"), str)
        text = spec.get("description") or ""
        if key in required:
            fields[key] = (kind, Field(description=text))
        else:
            fields[key] = (kind | None, Field(default=None, description=text))
    return create_model(f"{name}Args", **fields)


def _tools(turn):
    tools = []
    for name in turn.tool_names:
        if name in LANGCHAIN_TOOLS:
            tools.append(LANGCHAIN_TOOLS[name])
            continue
        if name not in SPECS:
            continue

        def run(_name=name, **kwargs):
            args = {key: value for key, value in kwargs.items() if value is not None}
            return str(turn.execute({"name": _name, "arguments": args}))[:TOOL_OUTPUT]

        tools.append(
            StructuredTool.from_function(
                func=run,
                name=name,
                description=SPECS[name][0],
                args_schema=_args_model(name),
            )
        )
    return tools


def build(turn):
    """The agent for this turn. The first model is the light one; middleware can replace it."""
    cfg = llm.config()
    if not cfg["api_key"]:
        raise RuntimeError("No LLM_API_KEY. Put a Gemini API key in .env.")
    model = llm.client(cfg["fast"], cfg["api_key"])
    return create_agent(
        model=model,
        # tools=_tools(turn),
        tools=LANGCHAIN_TOOLS.values(),
        system_prompt=turn.system or None,
        response_format=AgentReply,
        middleware=[
            llm.ModelChoice(turn),
            llm.ToolLog(),
            ModelCallLimitMiddleware(run_limit=30, exit_behavior="end"),
        ],
    )


def run_turn(prompt, model=None, session_id=None, outcome=None):
    """One turn, the same way a typed message runs.

    `session_id` continues an existing conversation. `outcome` receives the
    session id when the caller needs it.
    """
    prepare()
    turn = Turn(
        {
            "model": model,
            "tools": DEFAULT_TOOLS,
            "system": assistant_prompt(),
            "session_id": session_id,
        }
    )
    try:
        reply = turn.run(prompt)
    except RuntimeError as error:
        if outcome is not None:
            outcome["session_id"] = turn.session_id
            outcome["is_error"] = True
            outcome["result"] = str(error)
        raise
    if outcome is not None:
        outcome["session_id"] = turn.session_id
        outcome["result"] = reply
        outcome["reply"] = turn.reply
    return reply
