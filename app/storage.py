from pathlib import Path
from uuid import UUID


def object_path(root: Path, upload_id: UUID) -> Path:
    return root / "files" / upload_id.hex
