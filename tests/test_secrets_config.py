import io
import logging
from pathlib import Path
from secrets import token_hex

import pytest
from pydantic import ValidationError

from app.billing.config import BillingSettings
from app.config import Settings
from app.logging_setup import configure_logging


ROOT = Path(__file__).resolve().parents[1]


def test_secrets_loaded_from_environment_and_hidden_in_repr(monkeypatch):
    password, webhook, support = (token_hex(24) for _ in range(3))
    url = f"postgresql+psycopg://postgres:{password}@localhost/transcribai"
    monkeypatch.setenv("TRANSCRIBO_DATABASE_URL", url)
    monkeypatch.setenv("TRANSCRIBO_SUPPORT_PASSWORD", support)
    monkeypatch.setenv("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", webhook)
    config, billing = Settings(), BillingSettings()
    assert config.database_url == url
    assert config.support_password == support
    assert billing.webhook_secret() == webhook.encode()
    for value in (password, webhook, support):
        assert value not in repr(config) + str(config) + repr(billing) + str(billing)


@pytest.mark.parametrize("value", [None, "", "short"])
def test_missing_or_short_webhook_secret(monkeypatch, value):
    if value is None:
        monkeypatch.delenv("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", raising=False)
    else:
        monkeypatch.setenv("TRANSCRIBO_PAYMENT_WEBHOOK_SECRET", value)
    assert BillingSettings().webhook_secret() is None


def test_validation_error_does_not_display_input(monkeypatch):
    marker = token_hex(24)
    monkeypatch.setenv("TRANSCRIBO_UPLOAD_MAX_BYTES", marker)
    with pytest.raises(ValidationError) as error:
        Settings()
    assert marker not in str(error.value)


def test_existing_log_handler_does_not_emit_secret():
    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    names = ("uvicorn", "uvicorn.error", "uvicorn.access")
    old_loggers = [(logging.getLogger(n), logging.getLogger(n).handlers[:],
                    logging.getLogger(n).propagate, logging.getLogger(n).disabled) for n in names]
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.handlers = [handler]
    marker = token_hex(24)
    try:
        configure_logging()
        logging.getLogger("test.secret").warning("password=%s", marker)
        assert "external_log" in stream.getvalue()
        assert marker not in stream.getvalue()
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)
        for logger, handlers, propagate, disabled in old_loggers:
            logger.handlers = handlers
            logger.propagate = propagate
            logger.disabled = disabled
        handler.close()


def test_env_example_has_empty_secret_fields():
    values = dict(line.split("=", 1) for line in (ROOT / ".env.example").read_text().splitlines()
                  if line and not line.startswith("#"))
    for key in ("TRANSCRIBO_DB_PASSWORD", "TRANSCRIBO_SUPPORT_PASSWORD", "TRANSCRIBO_PAYMENT_WEBHOOK_SECRET"):
        assert values[key] == ""
    from sqlalchemy.engine import make_url
    assert make_url(values["TRANSCRIBO_DATABASE_URL"]).password is None
