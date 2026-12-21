"""Middleware that picks the Gemini model for each call inside the agent.

A normal turn uses the light model. A task uses the heavy model. When Google
says that model's free-tier daily quota is finished, the same call is retried
on the backup model. A temporary 503 is retried on the same model.
"""
import asyncio
import time

from langchain.agents.middleware import AgentMiddleware

from agent.model import gemini as llm
from agent.utils.logger import get_logger

log = get_logger("agent")
_exhausted = set()


def _name(model):
    return getattr(model, "model", None) or getattr(model, "model_name", "")


def _busy(error):
    """Google asked us to try the same model again in a moment."""
    text = str(error).lower()
    return "unavailable" in text or " 503" in text or text.startswith("503")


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
            backup = llm.config()["backup"]
            if not backup or backup == picked or not llm._free_tier_exhausted(error):
                raise
            if picked not in _exhausted:
                _exhausted.add(picked)
                log.warning("free tier finished for %s, using %s", picked, backup)
            fallback = self._client(backup)
            self.turn.model = _name(fallback) or backup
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
            backup = llm.config()["backup"]
            if not backup or backup == picked or not llm._free_tier_exhausted(error):
                raise
            if picked not in _exhausted:
                _exhausted.add(picked)
                log.warning("free tier finished for %s, using %s", picked, backup)
            fallback = self._client(backup)
            self.turn.model = _name(fallback) or backup
            return await self._acall(request, handler, fallback, backup)
