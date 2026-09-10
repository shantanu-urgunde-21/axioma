"""Lazy Loguru logging configuration without import-time filesystem side effects."""

import sys
from pathlib import Path
from typing import Optional

from loguru import logger

CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss}</green> | <level>{level: <8}</level> | "
    "<cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
)

_console_handler_id: Optional[int] = None

log = logger


def configure_logging(
    log_dir: Optional[Path] = None,
    *,
    stderr: bool = False,
    level: str = "INFO",
) -> None:
    """Configures console and optional rotating file log sinks explicitly."""
    global _console_handler_id
    logger.remove()
    sink = sys.stderr if stderr else sys.stdout
    _console_handler_id = logger.add(sink, format=CONSOLE_FORMAT, level=level)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        logger.add(
            str(log_dir / "app.log"),
            rotation="10 MB",
            retention="7 days",
            format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {name}:{function}:{line} - {message}",
            level="DEBUG",
        )


def use_stderr_console(level: str = "INFO") -> None:
    """Routes console log output to stderr so stdout stays clean for `--json`."""
    global _console_handler_id
    if _console_handler_id is not None:
        try:
            logger.remove(_console_handler_id)
        except ValueError:
            pass
    _console_handler_id = logger.add(sys.stderr, format=CONSOLE_FORMAT, level=level)
