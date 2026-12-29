"""Tools the model can call."""

from agent.tools.files import SPECS as FILE_SPECS
from agent.tools.files import TOOLS as FILE_TOOLS
from agent.tools.timers import SPECS as TIMER_SPECS
from agent.tools.timers import TOOLS as TIMER_TOOLS
from agent.tools.web import LANGCHAIN_TOOLS as WEB_LANGCHAIN_TOOLS
from agent.tools.system_time import LANGCHAIN_TOOLS as SYSTEM_TIME_LANGCHAIN_TOOLS

SPECS = {**FILE_SPECS, **TIMER_SPECS}
TOOLS = {**FILE_TOOLS, **TIMER_TOOLS}
LANGCHAIN_TOOLS = {
    item.name: item for item in (WEB_LANGCHAIN_TOOLS + SYSTEM_TIME_LANGCHAIN_TOOLS)
}

__all__ = ["SPECS", "TOOLS", "LANGCHAIN_TOOLS"]
