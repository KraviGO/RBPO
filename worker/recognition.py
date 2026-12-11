import json
from pathlib import Path
import subprocess
import sys
import wave
from tempfile import TemporaryDirectory

from pydantic import BaseModel, Field, TypeAdapter

from app.config import Settings
from app.media import FORMATS, PROCESS_ALLOC_LIMIT


class RecognitionError(Exception):
    pass


class Segment(BaseModel):
    start: float = Field(ge=0, allow_inf_nan=False)
    end: float = Field(gt=0, allow_inf_nan=False)
    text: str = Field(min_length=1, max_length=4_000)


segments_type = TypeAdapter(list[Segment])


def recognize(source: Path, expected_seconds: float, config: Settings) -> list[dict]:
    with TemporaryDirectory() as working_dir:
        prepared = Path(working_dir) / "audio.wav"
        try:
            subprocess.run(
                [
                    "ffmpeg", "-nostdin", "-v", "error", "-xerror", "-max_alloc", PROCESS_ALLOC_LIMIT,
                    "-protocol_whitelist", "file", "-format_whitelist", FORMATS, "-threads", "1",
                    "-i", str(source.resolve()), "-map", "0:a:0", "-vn",
                    "-t", str(expected_seconds + 1), "-ac", "1", "-ar", "16000",
                    "-c:a", "pcm_s16le", str(prepared),
                ],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                check=True, timeout=config.decode_seconds,
            )
            with wave.open(str(prepared)) as audio:
                actual_seconds = audio.getnframes() / audio.getframerate()
            if actual_seconds <= 0 or actual_seconds > expected_seconds + 0.5:
                raise RecognitionError("invalid_audio_duration")

            if config.recognizer == "stub":
                return [{"start": 0.0, "end": min(actual_seconds, 1.0), "text": "Учебная расшифровка"}]

            result = subprocess.run(
                [sys.executable, "-m", "worker.inference", str(prepared)],
                capture_output=True, check=True, timeout=config.recognition_seconds,
            )
            segments = segments_type.validate_python(json.loads(result.stdout))
        except subprocess.TimeoutExpired as error:
            raise RecognitionError("processing_timeout") from error
        except (subprocess.CalledProcessError, OSError, EOFError, wave.Error, ValueError) as error:
            raise RecognitionError("processing_failed") from error

    for segment in segments:
        if segment.end <= segment.start or segment.end > actual_seconds + 1:
            raise RecognitionError("invalid_recognition_result")
    return [segment.model_dump() for segment in segments]
