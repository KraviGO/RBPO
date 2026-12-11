from pathlib import Path
import subprocess
import wave
from tempfile import TemporaryDirectory


from app.config import Settings
from app.media import FORMATS, PROCESS_ALLOC_LIMIT


class RecognitionError(Exception):
    pass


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

            return [{"start": 0.0, "end": min(actual_seconds, 1.0), "text": "Учебная расшифровка"}]
        except subprocess.TimeoutExpired as error:
            raise RecognitionError("processing_timeout") from error
        except (subprocess.CalledProcessError, OSError, EOFError, wave.Error, ValueError) as error:
            raise RecognitionError("processing_failed") from error
