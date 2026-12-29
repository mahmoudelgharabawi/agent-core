"""Web tools. Search and page fetch go through ddgs."""

from ddgs import DDGS
from langchain.tools import tool
from langchain_community.tools import DuckDuckGoSearchRun
from langchain_community.utilities import DuckDuckGoSearchAPIWrapper

_ddg_search = DuckDuckGoSearchRun(
    api_wrapper=DuckDuckGoSearchAPIWrapper(region="us-en"),
    verbose=True,
)


@tool
def duckduckgo_search(query: str) -> str:
    """Search the web for current events and factual information."""
    try:
        return _ddg_search.invoke(query)
    except Exception as exc:
        return (
            f"Search failed for query {query!r}: {exc}. "
            "Try a simpler query without site: filters."
        )


@tool
def duckduckgo_fetch(url: str) -> str:
    """Fetch a URL and return its extracted text."""
    try:
        result = DDGS().extract(url, fmt="text_plain")
        content = result.get("content") or ""
        if isinstance(content, bytes):
            content = content.decode(errors="replace")
        text = str(content).strip()
        return text[:20_000] or "(empty page)"
    except Exception as exc:
        return f"Fetch failed for {url!r}: {exc}."


LANGCHAIN_TOOLS = [duckduckgo_search, duckduckgo_fetch]
