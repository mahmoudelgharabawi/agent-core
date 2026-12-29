from datetime import datetime

from langchain.tools import tool


@tool
def get_system_time(format: str = "%Y-%m-%d %H:%M:%S"):
    """Return the current local system date and time.

    format must be a Python strftime pattern such as %Y-%m-%d %H:%M:%S.
    """
    return datetime.now().strftime(format)


LANGCHAIN_TOOLS = [get_system_time]
