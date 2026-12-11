from dataclasses import dataclass
import json
import math
from pathlib import Path
import subprocess

from app.config import Settings

FORMATS = "wav,mp3,flac,ogg,mov,mp4,m4a,3gp,3g2,mj2,matroska,webm"
AUDIO_CODECS = {
    "aac", "alac", "flac", "mp3", "opus", "vorbis",
    "pcm_u8", "pcm_s16le", "pcm_s24le", "pcm_f32le",
}
VIDEO_CODECS = {"h264", "hevc", "av1", "vp8", "vp9", "mpeg4"}
PROCESS_ALLOC_LIMIT = str(64 * 1024 * 1024)


class InvalidMedia(Exception):
    pass


@dataclass(frozen=True)
class Media:
    kind: str
    seconds: float


def probe(path: Path, config: Settings) -> Media:
    try:
        process = subprocess.run(
            [
                "ffprobe", "-v", "error", "-max_alloc", PROCESS_ALLOC_LIMIT,
                "-protocol_whitelist", "file", "-format_whitelist", FORMATS,
                "-probesize", "1048576", "-analyzeduration", "3000000",
                "-show_entries", "format=format_name,duration:stream=codec_type,codec_name:"
                "stream_disposition=attached_pic", "-of", "json", "-i", str(path.resolve()),
            ],
            capture_output=True, check=True, timeout=config.probe_seconds,
        )
        if process.stderr:
            raise InvalidMedia
        metadata = json.loads(process.stdout)
        seconds = float(metadata["format"]["duration"])
        streams = metadata["streams"]
    except (subprocess.SubprocessError, KeyError, ValueError, TypeError) as error:
        raise InvalidMedia from error

    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    video = [
        stream for stream in streams
        if stream.get("codec_type") == "video" and not stream.get("disposition", {}).get("attached_pic")
    ]
    if (
        not audio
        or audio[0].get("codec_name") not in AUDIO_CODECS
        or any(stream.get("codec_name") not in VIDEO_CODECS for stream in video)
        or not math.isfinite(seconds)
        or seconds <= 0
    ):
        raise InvalidMedia
    return Media("video" if video else "audio", seconds)
