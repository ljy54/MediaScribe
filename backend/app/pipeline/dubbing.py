import os
import shutil
import wave
from pathlib import Path
from time import sleep

from ..config import settings
from ..providers.tts import TTSProvider
from ..services.job_state import JobError
from ..services.subtitle_quality import digest
from .media import run_render_tool

SAMPLE_RATE = 24000
FRAME_BYTES = 2
SILENCE = bytes(SAMPLE_RATE * FRAME_BYTES)


def wav_frames(path: Path) -> int:
    with wave.open(str(path)) as audio:
        if (audio.getframerate(), audio.getnchannels(), audio.getsampwidth()) != (
            SAMPLE_RATE,
            1,
            FRAME_BYTES,
        ):
            raise JobError("ERR_DUB_AUDIO", "Expected 24 kHz, mono PCM audio.")
        if audio.getnframes() < 1:
            raise JobError("ERR_DUB_AUDIO", "Synthesized audio is empty.")
        return audio.getnframes()


def clip_signature(text: str, voice: str, rate: int) -> str:
    return digest([text, voice, rate])


def synthesize_clip(
    text: str,
    *,
    cache_dir: Path,
    provider: TTSProvider,
    voice: str,
    rate: int,
    directory: Path,
    check,
    force: bool = False,
) -> tuple[Path, bool]:
    key = digest(
        [
            provider.name,
            provider.model,
            "wav-pcm24k-v2",
            clip_signature(text, voice, rate),
        ]
    )
    cached = cache_dir / f"{key}.wav"
    normalized = directory / "clip.wav"
    check()
    if not force:
        try:
            shutil.copyfile(cached, normalized)
            wav_frames(normalized)
            return normalized, True
        except (FileNotFoundError, EOFError, wave.Error, JobError):
            pass
    raw = directory / "clip.mp3"
    for attempt in range(settings.dub_tts_max_retries + 1):
        check()
        try:
            provider.synthesize(text, voice=voice, rate=rate, output=raw)
            break
        except JobError as error:
            if not error.retryable or attempt >= settings.dub_tts_max_retries:
                raise
            sleep(1 << attempt)
    trim = "silenceremove=start_periods=1:start_duration=0.015:start_threshold=-45dB"
    run_render_tool(
        [
            "-f",
            "mp3",
            "-i",
            raw.name,
            "-vn",
            "-af",
            f"{trim},areverse,{trim},areverse",
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            normalized.name,
        ],
        directory,
        check,
    )
    wav_frames(normalized)
    if not force:
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.replace(normalized, cached)
        shutil.copyfile(cached, normalized)
    return normalized, False


def fit_clip(
    clip: Path, frames_available: int, directory: Path, check
) -> tuple[Path, int, float]:
    frames = wav_frames(clip)
    if frames_available < 1:
        raise JobError("ERR_DUB_TIMING", "No time window is available for this cue.")
    if frames <= frames_available:
        return clip, frames, 1.0
    needed = frames / frames_available
    cap = settings.dub_max_tempo
    if needed <= cap + 0.01 and cap > 1:
        fit = directory / "fit.wav"
        for tempo in dict.fromkeys((min(cap, needed * 1.02), cap)):
            run_render_tool(
                [
                    "-i",
                    str(clip),
                    "-af",
                    f"atempo={tempo:.6f}",
                    "-ar",
                    str(SAMPLE_RATE),
                    fit.name,
                ],
                directory,
                check,
            )
            actual = wav_frames(fit)
            if actual <= frames_available:
                return fit, actual, tempo
    raise JobError(
        "ERR_DUB_TIMING",
        "Speech exceeds its time window. Shorten the translation, change rate, or adjust timing.",
    )


def write_silence(track, frames: int) -> None:
    while frames > 0:
        chunk = min(frames, SAMPLE_RATE)
        track.writeframesraw(SILENCE[: chunk * FRAME_BYTES])
        frames -= chunk
