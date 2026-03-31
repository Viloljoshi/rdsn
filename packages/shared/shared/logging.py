"""Structured logging configuration using structlog.

HIPAA NOTE: Never bind PHI fields (patient name, DOB, MRN, study description,
referring physician, etc.) to the structlog context. Only bind:
  - request_id (UUID, safe)
  - org_id (tenant identifier, safe)
  - action / event type (safe)
Any PHI that appears in a log line must be treated as a compliance incident.
"""

import logging
import sys

import structlog


def configure_logging(level: str, service_name: str) -> None:
    """Configure structlog for JSON structured logging.

    Stdlib logging (uvicorn, asyncpg, etc.) is routed through structlog's
    ProcessorFormatter so all log lines share the same JSON format.

    Call once at module level before the ASGI app is instantiated.
    Safe for single-worker uvicorn. If --workers N is introduced, move this
    call into the lifespan context manager so it fires per-worker after fork.
    """
    shared_processors: list[structlog.types.Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        structlog.stdlib.PositionalArgumentsFormatter(),
        structlog.processors.StackInfoRenderer(),
        structlog.processors.format_exc_info,
    ]

    structlog.configure(
        processors=[
            *shared_processors,
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared_processors,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.JSONRenderer(),
        ],
    )

    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.handlers = [handler]
    root_logger.setLevel(level.upper())

    # Suppress noisy loggers
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
