from math import isfinite

import numpy as np

from ..providers.asr import ASRSegment
from ..services.jobs import SAMPLE_RATE


def window_frame_count(pcm: bytes, nominal_frames: int) -> int:
    """Prefer a quiet split in the final second of a full ASR window."""
    frames = len(pcm) // 2
    if frames < nominal_frames:
        return frames
    step = SAMPLE_RATE // 50
    tail = np.frombuffer(pcm, dtype="<i2", offset=(frames - SAMPLE_RATE) * 2)
    blocks = tail.reshape(-1, step).astype(np.float32)
    rms = np.sqrt(np.mean(blocks**2, axis=1))
    quiet = np.flatnonzero(rms < 300)
    if quiet.size:
        return frames - SAMPLE_RATE + int(quiet[-1]) * step + step // 2
    return frames


def normalize_segments(
    raw: list[ASRSegment], start_frame: int, frames: int
) -> list[dict]:
    """Convert window-relative seconds (already remapped by Whisper VAD) to media milliseconds."""
    offset = start_frame * 1000 // SAMPLE_RATE
    ceiling = (start_frame + frames) * 1000 // SAMPLE_RATE

    def ms(value: float) -> int:
        return min(ceiling, max(offset, offset + round(value * 1000)))

    result = []
    for segment in raw:
        if not (isfinite(segment["start"]) and isfinite(segment["end"])):
            continue
        start = ms(segment["start"])
        end = ms(segment["end"])
        if start >= end or not segment["text"].strip():
            continue
        words = []
        for word in segment.get("words", []):
            if not (isfinite(word["start"]) and isfinite(word["end"])):
                continue
            word_start = max(start, ms(word["start"]))
            word_end = min(end, ms(word["end"]))
            if word_start < word_end and word["text"].strip():
                words.append(
                    {
                        "start_ms": word_start,
                        "end_ms": word_end,
                        "text": word["text"],
                        "probability": word["probability"]
                        if isfinite(word["probability"])
                        else None,
                    }
                )
        result.append(
            {
                "start_ms": start,
                "end_ms": end,
                "text": segment["text"].strip(),
                "words": words,
            }
        )
    return sorted(result, key=lambda row: (row["start_ms"], row["end_ms"]))
