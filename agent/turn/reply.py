"""Structured final answer for one turn."""

from pydantic import BaseModel, Field


class Source(BaseModel):
    title: str = Field(description="Page or result title.")
    url: str = Field(description="Full URL.")


class AgentReply(BaseModel):
    """Final structured answer for one chat turn."""

    answer: str = Field(
        description="Complete reply for the person, in plain sentences."
    )
    sources: list[Source] = Field(
        default_factory=list,
        description="Links used to support the answer. Empty if none.",
    )
    tools_used: list[str] = Field(
        default_factory=list,
        description="Tool names called this turn, such as duckduckgo_search.",
    )
