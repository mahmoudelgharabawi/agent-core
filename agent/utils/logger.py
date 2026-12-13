"""Colored logs for the agent and the scheduler.

Info is green, a warning is yellow, and an error is red. The model's answer
is not a log line; the caller prints that as plain text.
"""
import logging
import sys

from colorama import Fore, Style, init

init()

LEVEL_COLOR = {
    logging.DEBUG: Fore.CYAN,
    logging.INFO: Fore.GREEN,
    logging.WARNING: Fore.YELLOW,
    logging.ERROR: Fore.RED,
    logging.CRITICAL: Fore.RED + Style.BRIGHT,
}


class ColorFormatter(logging.Formatter):
    def format(self, record):
        color = LEVEL_COLOR.get(record.levelno, "")
        level = f"{color}{record.levelname:<7}{Style.RESET_ALL}"
        name = f"{Fore.CYAN}{record.name}{Style.RESET_ALL}"
        return f"{level} {name}  {record.getMessage()}"


def get_logger(name):
    """A logger that writes colored lines to stderr. Calling it twice is safe."""
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(ColorFormatter())
        logger.addHandler(handler)
    return logger
