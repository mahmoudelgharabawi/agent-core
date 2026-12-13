"""One turn: a model call, then tools, then another call, until it answers in text."""
import json
import queue
import secrets

from agent.db import store
from agent.db.store import append_transcript, load_messages, save_messages
from agent.model import gemini as llm
from agent.tools.local import (
    HARNESS_TOOLS, LOCAL, SPECS, ask_approval, build_system, call_harness, canon,
    classify_bash, is_secret, kill_proc, parse_disallowed, path_match, resolve,
    schema, task_prompt,
)

MAX_ROUNDS = 30
TOOL_OUTPUT = 12_000
EMPTY_USAGE = {"input_tokens": 0, "output_tokens": 0,
               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


def message_text(message):
    content = message.get("content")
    if isinstance(content, list):
        return "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return content or ""


class Turn:
    """One conversation with the model. A Task starts a nested turn."""

    def __init__(self, job, inbox, emit, cancel, *, nested=False, parent=None):
        self.job = job
        self.inbox = inbox
        self.emit = emit
        self.cancel = cancel
        self.nested = nested
        self.parent = parent
        self.procs = []
        self.kids = []
        self.usage = dict(EMPTY_USAGE)
        self.rounds = 0
        self.closed = False
        self.error = None
        self.failed = False
        self.model = llm.resolve(job.get("model"))
        self.harness = job.get("harness", True)
        self.disallowed = parse_disallowed(job.get("disallowed"))
        names = [part.strip() for part in (job.get("tools") or "").split(",") if part.strip()]
        if self.harness:
            names += [name for name in HARNESS_TOOLS if name not in names]
        self.tools = [schema(canon(name)) for name in names if canon(name) in SPECS]
        self.tool_names = [canon(name) for name in names if canon(name) in SPECS]
        self.system = build_system(job)
        self.messages = []
        self.session_id = None
        self.task_meta = None

    def stop(self):
        return self.cancel.is_set()

    def kill(self):
        for kid in self.kids:
            kid.kill()
        for proc in self.procs:
            kill_proc(proc)

    def fail(self, text):
        self.error = text
        if self.failed or self.nested:
            return
        self.failed = True
        self.emit_event({"type": "result", "is_error": True, "result": text,
                         "session_id": self.session_id, "usage": dict(self.usage), "total_cost_usd": 0})

    def emit_event(self, event):
        if not self.emit:
            return
        try:
            self.emit(event)
        except OSError:
            self.cancel.set()

    def open_session(self):
        requested = self.job.get("session_id")
        if self.job.get("fork"):
            messages = load_messages(requested) if requested else None
            if messages is None:
                self.fail("No conversation found for that session.")
                return False
            self.messages = messages
            self.session_id = secrets.token_hex(8)
            return True
        if requested:
            messages = load_messages(requested)
            if messages is None:
                self.fail("No conversation found for that session.")
                return False
            self.messages = messages
            self.session_id = requested
            return True
        self.session_id = secrets.token_hex(8)
        self.messages = []
        return True

    def save(self):
        if self.session_id:
            save_messages(self.session_id, self.messages, self.model)

    def add_user(self, texts):
        texts = [text for text in texts if text and text.strip()]
        if not texts:
            return
        self.messages.append({"role": "user", "content": "\n\n".join(texts)})
        if not self.nested:
            for text in texts:
                append_transcript(self.session_id, "person", text)

    def drain(self):
        """User messages that arrived while the model was working. None means
        the input is closed: nothing further is coming, but this turn still finishes."""
        texts = []
        if self.inbox is None:
            return texts
        while True:
            try:
                item = self.inbox.get_nowait()
            except queue.Empty:
                break
            if item is None:
                self.closed = True
                break
            content = (item.get("message") or {}).get("content")
            if isinstance(content, str) and content.strip():
                texts.append(content)
        return texts

    def wait_input(self):
        """Block until a message arrives or the input closes."""
        if self.inbox is None:
            return [], True
        while not self.stop():
            try:
                item = self.inbox.get(timeout=0.5)
            except queue.Empty:
                continue
            if item is None:
                self.closed = True
                return self.drain(), True
            content = (item.get("message") or {}).get("content")
            texts = [content] if isinstance(content, str) and content.strip() else []
            texts += self.drain()
            return texts, self.closed
        return [], True

    def packed(self):
        return [{"role": "system", "content": self.system}, *self.messages]

    def call_model(self, use_tools):
        try:
            message, usage = llm.complete(self.packed(), self.tools if use_tools else [], self.model)
        except RuntimeError as error:
            self.fail(str(error))
            return None, None
        for key in self.usage:
            self.usage[key] += usage.get(key, 0)
        return message, usage

    def split(self, message):
        text = message_text(message)
        calls = []
        for index, call in enumerate(message.get("tool_calls") or []):
            function = call.get("function") or {}
            raw = function.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw or {})
            except (json.JSONDecodeError, TypeError):
                args = None
            calls.append({"id": call.get("id") or f"call_{self.rounds}_{index}",
                          "name": canon(function.get("name")), "arguments": args})
        return text, calls

    def store_assistant(self, text, calls, raw=None):
        stored = {"role": "assistant", "content": text or ""}
        if calls:
            stored["tool_calls"] = [{
                "id": call["id"], "type": "function",
                "function": {"name": call["name"], "arguments": json.dumps(call["arguments"] or {})},
            } for call in calls]
        # Gemini rejects the next step if this copy, thought signature included, is dropped.
        if raw and raw.get("_lc"):
            stored["_lc"] = raw["_lc"]
        self.messages.append(stored)

    def emit_assistant(self, text, calls, usage):
        blocks = []
        if text:
            blocks.append({"type": "text", "text": text})
        for call in calls:
            blocks.append({"type": "tool_use", "id": call["id"], "name": call["name"],
                           "input": call["arguments"] or {}})
        if not blocks:
            return
        self.emit_event({"type": "assistant", "message": {
            "role": "assistant", "content": blocks,
            "usage": usage or dict(EMPTY_USAGE)}})

    def permit(self, name, args):
        path = ""
        if args.get("file_path") or args.get("path"):
            path = str(resolve(args.get("file_path") or args.get("path")))
        for tool, pattern in self.disallowed:
            if tool != name:
                continue
            if pattern is None or (path and path_match(pattern, path)):
                return "deny"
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
        detail = (args.get("command") or args.get("file_path") or args.get("query")
                  or args.get("url") or args.get("name") or args.get("prompt") or args.get("cron") or "")
        print(f"agent: {name} {str(detail)[:80]}")
        if decision == "deny":
            return "error: that isn't allowed. Don't try another way; tell the person."
        if decision == "ask":
            if not self.harness:
                return "error: that needs the person's approval, and this chat can't ask."
            allowed, reason = ask_approval(name, args)
            if not allowed:
                return f"error: {reason} Don't try to get the same thing done another way."
        if name in LOCAL:
            try:
                return LOCAL[name](self, args)
            except Exception as error:
                return f"error: {error}"
        if name in HARNESS_TOOLS:
            return call_harness(name, args)
        return f"error: no tool {name}"

    def spawn(self, description):
        task_id = secrets.token_hex(4)
        store.start_task(self.session_id, task_id, description)

        def log_event(event):
            if event.get("type") == "assistant":
                store.log_task(task_id, event["message"])

        tools = ",".join(name for name in self.tool_names if name != "Task")
        heavy = llm.config()["heavy"]
        child = Turn(
            {"model": heavy, "tools": tools, "system": task_prompt(), "harness": self.harness,
             "disallowed": self.job.get("disallowed") or [], "workspace": True},
            None, log_event, self.cancel, nested=True, parent=self)
        child.task_meta = task_id
        child.open_session()
        self.kids.append(child)
        print(f"agent: task {description!r} on {heavy}")
        return child

    def finish_task(self):
        if self.task_meta:
            store.finish_task(self.task_meta)

    def respond(self, texts):
        """Run tools until the model answers in text. None means the turn failed
        or was cancelled (an error result was already sent, unless this is a task)."""
        self.add_user(texts)
        while not self.stop():
            extra = self.drain()
            if extra:
                self.add_user(extra)
            self.rounds += 1
            force = self.rounds > MAX_ROUNDS
            if force:
                self.messages.append({"role": "user", "content":
                                      "Stop using tools. Reply to the person now with what you did and what you found."})
            message, usage = self.call_model(use_tools=not force)
            if message is None or self.stop():
                return None
            text, calls = self.split(message)
            if force:
                calls = []
            self.store_assistant(text, calls, message)
            self.emit_assistant(text, calls, usage)
            self.save()
            if force or not calls:
                reply = text.strip() or "I don't have anything to add."
                if not self.nested:
                    append_transcript(self.session_id, "agent", reply)
                return reply
            for call in calls:
                if self.stop():
                    return None
                result = self.execute(call)
                self.messages.append({"role": "tool", "tool_call_id": call["id"],
                                      "content": str(result)[:TOOL_OUTPUT]})
            self.save()
        return None

    def emit_result(self, text):
        self.emit_event({"type": "result", "is_error": False, "result": text,
                         "session_id": self.session_id, "usage": dict(self.usage), "total_cost_usd": 0})

    def loop(self):
        """Each batch of user messages produces one result."""
        if not self.open_session():
            return
        print(f"agent: session {self.session_id} model {llm.resolve(self.model)}")
        while not self.stop():
            texts, closed = self.wait_input()
            if self.stop() or not texts:
                break
            reply = self.respond(texts)
            if reply is None:
                break
            self.emit_result(reply)
            if closed or self.closed or self.stop():
                break
