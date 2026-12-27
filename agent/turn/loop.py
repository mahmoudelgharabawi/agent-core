"""One turn: load the conversation, run the agent, save, and return the reply."""

import json
import secrets

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage, message_to_dict

from agent.db import store
from agent.db.store import append_transcript, load_messages, save_messages
from agent.model import gemini as llm
from agent.tools import MCP_TOOLS, NORMAL_TOOLS, SPECS
from agent.tools.access import (
    build_system,
    classify_bash,
    is_secret,
    kill_proc,
    resolve,
    task_prompt,
)
from agent.turn.build import build
from agent.utils.logger import get_logger

log = get_logger("agent")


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
        self.tool_names = [name for name in names if name in SPECS]
        self.system = build_system(job)
        self.messages = []
        self.session_id = None
        self.task_meta = None

    def kill(self):
        for kid in self.kids:
            kid.kill()
        for proc in self.procs:
            kill_proc(proc)

    def open_session(self):
        requested = self.job.get("session_id")
        if requested:
            messages = load_messages(requested)
            if messages is None:
                raise RuntimeError("No conversation found for that session.")
            self.messages = messages
            self.session_id = requested
            return
        self.session_id = secrets.token_hex(8)
        self.messages = []

    def save(self):
        if self.session_id:
            save_messages(self.session_id, self.messages, self.model)

    def add_user(self, text):
        text = (text or "").strip()
        if not text:
            return
        self.messages.append({"role": "user", "content": text})
        if not self.nested:
            append_transcript(self.session_id, "person", text)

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
        tools = NORMAL_TOOLS if name in NORMAL_TOOLS else MCP_TOOLS
        if name not in tools:
            return f"error: no tool {name}"
        try:
            return tools[name](self, args)
        except Exception as error:
            return f"error: {error}"

    def spawn(self, description):
        task_id = secrets.token_hex(4)
        store.start_task(self.session_id, task_id, description)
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
            store.finish_task(self.task_meta)

    def _stored(self, message):
        if isinstance(message, ToolMessage):
            content = message.content if isinstance(message.content, str) else llm._text(message.content)
            return {
                "role": "tool",
                "content": content,
                "tool_call_id": message.tool_call_id,
                "_lc": message_to_dict(message),
            }
        if isinstance(message, AIMessage):
            calls = []
            for call in message.tool_calls or []:
                calls.append({
                    "id": call.get("id") or "",
                    "type": "function",
                    "function": {
                        "name": call.get("name"),
                        "arguments": json.dumps(call.get("args") or {}),
                    },
                })
            stored = {
                "role": "assistant",
                "content": llm._text(message.content),
                "_lc": message_to_dict(message),
            }
            if calls:
                stored["tool_calls"] = calls
            return stored
        return {
            "role": "user",
            "content": llm._text(message.content),
            "_lc": message_to_dict(message),
        }

    def run(self, prompt):
        """Run the agent until it answers in text. Returns the reply."""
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
        self.save()
        reply = ""
        for message in reversed(result["messages"]):
            if isinstance(message, AIMessage):
                reply = llm._text(message.content).strip()
                break
        reply = reply or "I don't have anything to add."
        if not self.nested:
            append_transcript(self.session_id, "agent", reply)
        return reply
