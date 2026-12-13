"""Middleware that picks the Gemini model for each call inside the agent.

A normal turn uses the light model. A task uses the heavy model. When Google
says that model's free-tier daily quota is finished, the same call is retried
on the backup model.
"""
from langchain.agents.middleware import AgentMiddleware

from agent.model import gemini as llm
from agent.utils.logger import get_logger

log = get_logger("agent")
_exhausted = set()


def _name(model):
    return getattr(model, "model", None) or getattr(model, "model_name", "")


class ModelChoice(AgentMiddleware):
    """Passed to create_agent as middleware=[ModelChoice(turn)]."""

    def __init__(self, turn):
        super().__init__()
        self.turn = turn

    def _pick(self):
        cfg = llm.config()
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
        cfg = llm.config()
        if not cfg["api_key"]:
            raise RuntimeError("No LLM_API_KEY. Put a Gemini API key in .env.")
        return llm.client(name, cfg["api_key"])

    def _run(self, request, handler):
        picked = self._pick()
        chosen = self._client(picked)
        self.turn.model = _name(chosen) or picked
        try:
            return handler(request.override(model=chosen))
        except Exception as error:
            backup = llm.config()["backup"]
            if not backup or backup == picked or not llm._free_tier_exhausted(error):
                raise
            if picked not in _exhausted:
                _exhausted.add(picked)
                log.warning("free tier finished for %s, using %s", picked, backup)
            fallback = self._client(backup)
            self.turn.model = _name(fallback) or backup
            return handler(request.override(model=fallback))

    def wrap_model_call(self, request, handler):
        return self._run(request, handler)

    async def awrap_model_call(self, request, handler):
        picked = self._pick()
        chosen = self._client(picked)
        self.turn.model = _name(chosen) or picked
        try:
            return await handler(request.override(model=chosen))
        except Exception as error:
            backup = llm.config()["backup"]
            if not backup or backup == picked or not llm._free_tier_exhausted(error):
                raise
            if picked not in _exhausted:
                _exhausted.add(picked)
                log.warning("free tier finished for %s, using %s", picked, backup)
            fallback = self._client(backup)
            self.turn.model = _name(fallback) or backup
            return await handler(request.override(model=fallback))
