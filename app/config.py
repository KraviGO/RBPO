from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TRANSCRIBO_", hide_input_in_errors=True)

    database_url: str = Field(default="postgresql+psycopg:///transcribai", repr=False)
    storage: Path = Path("storage")
    upload_max_bytes: int = Field(default=64 * 1024 * 1024, gt=0)
    upload_seconds: float = Field(default=120, gt=0)
    upload_concurrency: int = Field(default=4, gt=0)
    # Body limits for non-upload routes; uploads stream with upload_max_bytes (app/request_limits.py).
    request_max_bytes: int = Field(default=64 * 1024, gt=0)
    transcript_edit_max_bytes: int = Field(default=4 * 1024 * 1024, gt=0)
    probe_seconds: float = Field(default=10, gt=0)
    decode_seconds: float = Field(default=180, gt=0)
    recognition_seconds: float = Field(default=1800, gt=0)
    worker_poll_seconds: float = Field(default=1, gt=0)
    recognizer: Literal["stub", "whisper"] = "whisper"
    whisper_model: str = "tiny"
    whisper_local_only: bool = True
    support_email: str | None = None
    support_password: str | None = Field(default=None, repr=False)


@lru_cache
def settings() -> Settings:
    return Settings()
