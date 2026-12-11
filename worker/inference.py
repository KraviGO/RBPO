import json
import sys
import wave

from faster_whisper import WhisperModel
import numpy as np

from app.config import settings


def main():
    config = settings()
    model = WhisperModel(
        config.whisper_model, device="cpu", compute_type="int8",
        cpu_threads=2, num_workers=1, local_files_only=config.whisper_local_only,
    )
    with wave.open(sys.argv[1]) as audio:
        if (audio.getnchannels(), audio.getsampwidth(), audio.getframerate()) != (1, 2, 16000):
            raise ValueError("Expected 16 kHz mono PCM.")
        samples = np.frombuffer(audio.readframes(audio.getnframes()), dtype="<i2").astype(np.float32)
    samples /= 32768
    segments, _ = model.transcribe(samples, beam_size=1)
    results = [
        {"start": part.start, "end": part.end, "text": part.text.strip()}
        for part in segments if part.text.strip()
    ]
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()
