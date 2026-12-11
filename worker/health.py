from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import engine
from app.models import Job


def main() -> None:
    config = settings()
    if config.recognizer == "whisper" and not (Path(config.whisper_model) / "model.bin").is_file():
        raise SystemExit("Local recognition model is unavailable.")

    with Session(engine()) as db:
        db.execute(select(Job.id).limit(1))


if __name__ == "__main__":
    main()
