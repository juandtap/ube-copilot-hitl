"""Configuración de logging estructurado en JSON con loguru."""

import inspect
import json
import logging
import sys
import traceback
from typing import Any

from loguru import logger


class InterceptHandler(logging.Handler):
    """Redirige registros del módulo estándar logging hacia loguru."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            level: str | int = logger.level(record.levelname).name
        except ValueError:
            level = record.levelno

        frame, depth = inspect.currentframe(), 0
        while frame and (depth == 0 or frame.f_code.co_filename == logging.__file__):
            frame = frame.f_back
            depth += 1

        logger.opt(depth=depth, exception=record.exc_info).log(level, record.getMessage())


def _build_json_sink(service: str, environment: str):
    """Construye un sink que serializa cada log como una línea JSON compacta."""

    def _sink(message: Any) -> None:
        record = message.record
        payload: dict[str, Any] = {
            "timestamp": record["time"].isoformat(),
            "level": record["level"].name,
            "service": service,
            "environment": environment,
            "logger": record["name"],
            "module": record["module"],
            "function": record["function"],
            "line": record["line"],
            "message": record["message"],
        }

        if record["extra"]:
            payload.update(record["extra"])

        exc = record["exception"]
        if exc is not None:
            payload["exception"] = "".join(
                traceback.format_exception(exc.type, exc.value, exc.traceback)
            )

        sys.stdout.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()

    return _sink


def configure_logging(
    *,
    level: str = "INFO",
    service: str = "ube-copilot-hitl",
    environment: str = "development",
) -> None:
    """Configura loguru en modo JSON estructurado e intercepta loggers estándar."""
    logger.remove()
    logger.add(
        _build_json_sink(service=service, environment=environment),
        level=level.upper(),
        enqueue=False,
        backtrace=False,
        diagnose=False,
    )

    logging.root.handlers = [InterceptHandler()]
    logging.root.setLevel(level.upper())

    for logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access", "fastapi"):
        std_logger = logging.getLogger(logger_name)
        std_logger.handlers = [InterceptHandler()]
        std_logger.propagate = False
