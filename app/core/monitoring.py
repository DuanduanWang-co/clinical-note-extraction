"""Logs and metrics. Neither may contain notes, questions, answers or keys."""
import json
import logging
import sys
from datetime import UTC, datetime
from traceback import extract_tb

from prometheus_client import Counter, Gauge, Histogram

REQUESTS = Counter("app_requests_total", "Requests", ["method", "route", "status"])
SECONDS = Histogram("app_request_seconds", "Time to answer a request", ["route"],
                    buckets=(.05, .1, .5, 1, 5, 15, 60, 300))
JOBS = Counter("app_jobs_total", "Finished extraction jobs", ["model", "status"])
TOKENS = Counter("app_tokens_total", "Tokens used by successful extractions and questions", ["model", "kind"])
ERRORS = Counter("app_internal_errors", "Unexpected errors in requests, jobs and health checks")
HEALTHY = Gauge("app_healthy", "1 if the database and background workers work")
WAITING = Gauge("app_jobs_waiting", "Extraction jobs waiting to run")

logger = logging.getLogger("app")


class JsonLines(logging.Formatter):
    """One JSON object per line. Tracebacks are left out: they can contain a note."""

    def format(self, record: logging.LogRecord) -> str:
        fields = getattr(record, "fields", {})
        time = datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds")
        level = record.levelname.lower()
        return json.dumps({"time": time, "level": level, "event": record.getMessage(), **fields})


def configure_logging() -> None:
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonLines())
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


def log(event: str, level: int = logging.INFO, **fields) -> None:
    logger.log(level, event, extra={"fields": fields})


def log_error(event: str, error: Exception, **fields) -> None:
    """Log only the type and place: the exception text may contain the note."""
    ERRORS.inc()
    place = extract_tb(error.__traceback__)[-1]
    log(event, logging.ERROR, error=type(error).__name__, place=f"{place.filename}:{place.lineno}", **fields)


def count_tokens(model_id: str, prompt: int, completion: int) -> None:
    TOKENS.labels(model_id, "prompt").inc(prompt)
    TOKENS.labels(model_id, "completion").inc(completion)
