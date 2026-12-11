import json
import logging
from datetime import datetime, timezone

ALLOWED_FIELDS = frozenset({
    "request_id", "user_id", "order_id", "event_id", "job_id", "reason",
    "status_code", "method", "route", "duration_ms", "exc_type", "frames",
})


class AllowlistJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
        }
        fields = getattr(record, "fields", None)
        if fields is None:
            entry["event"] = "external_log"
            return json.dumps(entry, ensure_ascii=False)
        entry["event"] = record.msg if isinstance(record.msg, str) else "unknown"
        for key in ALLOWED_FIELDS:
            if fields.get(key) is not None:
                entry[key] = fields[key]
        return json.dumps(entry, ensure_ascii=False)


def log_event(logger: logging.Logger, event: str, level: int = logging.INFO, **fields) -> None:
    logger.log(level, event, extra={"fields": fields})


def configure_logging(level: int = logging.INFO) -> None:
    root = logging.getLogger()
    if not root.handlers:
        root.addHandler(logging.StreamHandler())
    # Every existing output handler must use the same safe formatter.
    for handler in root.handlers:
        handler.setFormatter(AllowlistJsonFormatter())
    root.setLevel(level)
    logging.getLogger("uvicorn.access").disabled = True
    for name in ("uvicorn", "uvicorn.error"):
        logger = logging.getLogger(name)
        logger.handlers = []
        logger.propagate = True
