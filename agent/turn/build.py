"""Build the LangChain agent for one turn.

create_agent owns the model/tool loop. ModelChoice, passed in middleware,
picks the light, heavy, or backup Gemini model before each call.
"""
from pydantic import Field, create_model

from langchain.agents import create_agent
from langchain.agents.middleware import ModelCallLimitMiddleware
from langchain_core.tools import StructuredTool

from agent.middleware.model import ModelChoice
from agent.model import gemini as llm
from agent.tools import SPECS

TYPES = {"string": str, "integer": int, "number": float}
TOOL_OUTPUT = 12_000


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
        if name not in SPECS:
            continue

        def run(_name=name, **kwargs):
            args = {key: value for key, value in kwargs.items() if value is not None}
            return str(turn.execute({"name": _name, "arguments": args}))[:TOOL_OUTPUT]

        tools.append(StructuredTool.from_function(
            func=run,
            name=name,
            description=SPECS[name][0],
            args_schema=_args_model(name),
        ))
    return tools


def build(turn):
    """The agent for this turn. The first model is the light one; middleware can replace it."""
    cfg = llm.config()
    if not cfg["api_key"]:
        raise RuntimeError("No LLM_API_KEY. Put a Gemini API key in .env.")
    model = llm.client(cfg["fast"], cfg["api_key"])
    return create_agent(
        model=model,
        tools=_tools(turn),
        system_prompt=turn.system or None,
        middleware=[
            ModelChoice(turn),
            ModelCallLimitMiddleware(run_limit=30, exit_behavior="end"),
        ],
    )
