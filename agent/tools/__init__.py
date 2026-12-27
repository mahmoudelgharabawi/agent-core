"""The tool catalog. Normal tools stay on this machine. MCP tools call outside it."""

from agent.tools.mcp import MCP_TOOLS, SPECS as MCP_SPECS
from agent.tools.normal import NORMAL_TOOLS, SPECS as NORMAL_SPECS

SPECS = {**NORMAL_SPECS, **MCP_SPECS}

__all__ = ["MCP_TOOLS", "NORMAL_TOOLS", "SPECS"]
