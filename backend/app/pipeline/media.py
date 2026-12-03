import json
import subprocess
import time
import wave
from pathlib import Path
from typing import Callable

from ..config import settings
from ..services.job_state import JobError
from ..services.jobs import SAMPLE_RATE

MEDIA_FORMATS = (
    "aac,aiff,amr,asf,flac,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,mp3,ogg,wav"
)


def run_render_tool(args: list[str], workdir: Path, check: Callable[[], None],
                    progress: Callable[[int], None] | None = None) -> None:
    deadline = time.monotonic() + settings.video_render_timeout_seconds
    check()
    progress_path = workdir / "ffmpeg-progress.txt"
    progress_path.unlink(missing_ok=True)
    command = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    if progress is not None:
        command.extend(["-progress", progress_path.name, "-stats_period", "1"])
    with (workdir / "ffmpeg-errors.txt").open("wb") as errors:
        try:
            process = subprocess.Popen(command + args, cwd=workdir, stdout=subprocess.DEVNULL, stderr=errors)
        except FileNotFoundError:
            raise JobError("ERR_MEDIA_TOOL_MISSING", "FFmpeg is unavailable on the worker.") from None
        with process:
            try:
                while process.poll() is None:
                    time.sleep(0.25)
                    check()
                    if time.monotonic() >= deadline:
                        raise JobError("ERR_MEDIA_TIMEOUT", "FFmpeg render timed out.", retryable=True)
                    if progress is not None and progress_path.exists():
                        lines = progress_path.read_text(errors="replace").splitlines()
                        last = next((line for line in reversed(lines) if line.startswith("out_time_us=")), "")
                        value = last.partition("=")[2]
                        if value.isdigit():
                            progress(int(value) // 1000)
                if process.returncode:
                    raise JobError("ERR_VIDEO_RENDER", "FFmpeg could not render the requested output.")
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def run_media_tool(args: list[str]) -> bytes:
    try:
        result = subprocess.run(
            args,
            capture_output=True,
            timeout=settings.media_tool_timeout_seconds,
            check=True,
        )
    except FileNotFoundError:
        raise JobError(
            "ERR_MEDIA_TOOL_MISSING", f"{args[0]} is unavailable on the worker."
        ) from None
    except subprocess.TimeoutExpired:
        raise JobError(
            "ERR_MEDIA_TIMEOUT", f"{args[0]} timed out.", retryable=True
        ) from None
    except subprocess.CalledProcessError:
        raise JobError(
            "ERR_MEDIA_UNREADABLE", "The media file could not be decoded."
        ) from None
    return result.stdout


def probe_media(source: Path) -> dict:
    if not source.is_file():
        raise JobError("ERR_MEDIA_MISSING", "The original media file is unavailable.")
    raw = run_media_tool(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            MEDIA_FORMATS,
            "-show_entries",
            "format=format_name,duration,bit_rate:stream=index,codec_type,codec_name,width,height,sample_rate,channels",
            "-of",
            "json",
            str(source),
        ]
    )
    info = json.loads(raw)
    streams = info.get("streams", [])
    audio = [stream for stream in streams if stream.get("codec_type") == "audio"]
    if not audio:
        raise JobError(
            "ERR_MEDIA_NO_AUDIO", "The media file does not contain an audio track."
        )
    try:
        duration_seconds = float(info.get("format", {}).get("duration", "nan"))
    except (ValueError, TypeError):
        duration_seconds = float("nan")
    if duration_seconds > settings.max_media_seconds:
        raise JobError("ERR_MEDIA_TOO_LONG", "The media exceeds the duration limit.")
    return {
        "duration_ms": round(duration_seconds * 1000) if 0 <= duration_seconds <= settings.max_media_seconds else None,
        "format": info.get("format", {}).get("format_name"),
        "bit_rate": info.get("format", {}).get("bit_rate"),
        "audio_streams": len(audio),
        "kind": "video"
        if any(s.get("codec_type") == "video" for s in streams)
        else "audio",
        "streams": streams,
    }


def extract_audio(source: Path, output: Path) -> int:
    run_media_tool(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            MEDIA_FORMATS,
            "-i",
            str(source),
            "-map",
            "0:a:0",
            "-vn",
            "-t",
            str(settings.max_media_seconds + 1),
            "-ac",
            "1",
            "-ar",
            str(SAMPLE_RATE),
            "-c:a",
            "pcm_s16le",
            str(output),
        ]
    )
    with wave.open(str(output), "rb") as wav:
        frames = wav.getnframes()
    if not frames:
        raise JobError("ERR_MEDIA_NO_AUDIO", "The extracted audio is empty.")
    if frames > settings.max_media_seconds * SAMPLE_RATE:
        raise JobError("ERR_MEDIA_TOO_LONG", "The media exceeds the duration limit.")
    return frames
