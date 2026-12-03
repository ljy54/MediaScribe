"""Submit and execute immutable video and dubbing operations."""

import logging
import os
import shutil
import tempfile
import wave
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
from threading import BoundedSemaphore
from time import monotonic
from uuid import UUID, uuid4

from sqlmodel import Session, select

from ..config import settings
from ..db.jobs import (
    RUNNING,
    ExportRecord,
    Job,
    JobStatus,
    JobType,
    Lease,
    MediaAsset,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..observability import trace_id
from ..pipeline import dubbing
from ..pipeline.media import MEDIA_FORMATS, probe_media, run_render_tool
from ..providers.tts import VOICES, get_tts_provider
from . import exports, jobs, subtitle_quality
from .job_state import JobConflict, JobError
from .queue import queue
from .subtitles import format_timeline

LOGGER = logging.getLogger(__name__)
VIDEO_INPUT_ARGS = ["-protocol_whitelist", "file", "-format_whitelist", MEDIA_FORMATS]


def supported_voices(lang: str) -> tuple[str, ...]:
    return VOICES.get(lang.lower().split("-")[0], ())


def _take_key(cue: dict, voice: str, rate: int) -> str:
    signature = dubbing.clip_signature(cue["target_text"], voice, rate)
    return subtitle_quality.digest([cue["stable_id"], cue["part"], signature])


def _available(record: ExportRecord | None) -> bool:
    if record is None or record.expires_at <= now_ms():
        return False
    path = Path(record.storage_path)
    try:
        return path.is_file() and path.stat().st_size == record.size_bytes
    except FileNotFoundError:
        return False


def submit(
    job_id: UUID,
    *,
    team_id: UUID,
    lang: str,
    version: str,
    include_speakers: bool,
    mode: str,
    voice: str | None,
    rate: int,
    mix: str,
    cue_id: str | None = None,
    regenerate: bool = False,
) -> tuple[dict, bool]:
    lang = lang.lower()
    with write_session(get_engine()) as session:
        parent = session.get(Job, job_id)
        if (
            parent is None
            or parent.team_id != team_id
            or parent.parent_job_id is not None
        ):
            raise JobError("ERR_JOB_NOT_FOUND", "Source job not found.")
        asset = session.get(MediaAsset, parent.asset_id)
        if parent.status != JobStatus.DONE or not subtitle_quality.enabled_for(
            parent, asset
        ):
            raise JobConflict("Choose a completed video localization job.")
        timeline = subtitle_quality.build_timeline(
            session, parent, lang, include_speakers=include_speakers
        )
        if timeline["version"] != version:
            raise JobError(
                "ERR_VERSION_CONFLICT",
                "Subtitle inputs changed. Refresh and submit again.",
            )
        cues = timeline["cues"]
        if mode == "clip":
            cues = [
                c
                for c in cues
                if c["id"] == cue_id and not c["blocking"] and c["target_text"].strip()
            ]
            if len(cues) != 1:
                raise JobError(
                    "ERR_SUBTITLE_QUALITY",
                    "Choose a current cue with a verified translation.",
                )
        else:
            subtitle_quality.require_ready(timeline)

        takes = {}
        if mode != "subtitles" and voice not in supported_voices(lang):
            raise JobError(
                "ERR_DUB_VOICE", "Choose a supported voice for the target language."
            )
        if mode == "dub":
            clip_rows = session.exec(
                select(ExportRecord)
                .where(
                    ExportRecord.job_id == job_id,
                    ExportRecord.format == "wav",
                    ExportRecord.expires_at > now_ms(),
                )
                .order_by(ExportRecord.created_at.desc(), ExportRecord.id)
            )
            signatures = {_take_key(c, voice, rate) for c in cues}
            for record in clip_rows:
                signature = record.options.get("take_key")
                # Only takes the editor explicitly regenerated can supersede the shared synthesis cache.
                if (
                    signature in signatures
                    and signature not in takes
                    and record.options.get("regenerate")
                    and _available(record)
                ):
                    takes[signature] = str(record.id)

        options = {
            "profile": 1,
            "mode": mode,
            "subtitle_version": version,
            "lang": lang,
            "revision_version": timeline["revision_version"],
            "include_speakers": include_speakers,
            "voice": voice if mode != "subtitles" else None,
            "rate": rate if mode != "subtitles" else 0,
            "mix": mix if mode == "dub" else None,
        }
        key = subtitle_quality.digest(
            [str(job_id), asset.sha256, options, cue_id, regenerate, takes]
        )
        existing = session.exec(select(Job).where(Job.idempotency_key == key)).first()
        if existing:
            if existing.status in (JobStatus.QUEUED, *RUNNING):
                return jobs.job_snapshot(existing), False
            result_ids = (existing.input_snapshot or {}).get("results") or []
            if (
                existing.status == JobStatus.DONE
                and result_ids
                and not regenerate
                and all(
                    _available(session.get(ExportRecord, UUID(rid)))
                    for rid in result_ids
                )
            ):
                return jobs.job_snapshot(existing), False
            if existing.status in (JobStatus.FAILED, JobStatus.CANCELED):
                existing.error_code = existing.error_message = None
                existing.attempts = existing.progress = 0
                existing.status = JobStatus.QUEUED
                jobs._emit(session, existing)
                queued = existing
            else:
                existing.idempotency_key = subtitle_quality.digest(
                    [key, str(existing.id)]
                )
                session.add(existing)
                session.flush()
                queued = None
        else:
            queued = None
        if queued is None:
            queued = Job(
                team_id=team_id,
                parent_job_id=parent.id,
                asset_id=parent.asset_id,
                type=JobType.RENDER,
                input_snapshot={
                    **options,
                    "asset_sha256": asset.sha256,
                    "cues": cues,
                    "takes": takes,
                    "regenerate": regenerate,
                },
                language=parent.language,
                target_langs=[lang],
                idempotency_key=key,
                trace_id=trace_id(),
                stage=JobStatus.RENDERING,
                title=asset.filename,
            )
            session.add(queued)
            session.flush()
            jobs._emit(session, queued)
        result = jobs.job_snapshot(queued)
    queue.publish(queued.id)
    return result, True


@lru_cache(maxsize=1)
def _render_slots() -> BoundedSemaphore:
    return BoundedSemaphore(settings.video_render_concurrency)


def _checksum(path: Path) -> str:
    with path.open("rb") as data:
        return file_digest(data, "sha256").hexdigest()


def _write_dialogue(
    directory: Path, job: Job, source_duration: int, check, lease: Lease
) -> tuple[list[dict], dict]:
    snapshot = job.input_snapshot
    cues = snapshot["cues"]
    voice, rate = snapshot["voice"], snapshot["rate"]
    cache_dir = settings.data_dir / "tts-cache" / str(job.team_id)
    provider = get_tts_provider()
    aligned = []
    total_chars = calls = hits = 0
    cursor_frames = 0
    recorded_progress = 5
    frame_per_ms = dubbing.SAMPLE_RATE // 1000
    with wave.open(str(directory / "dialogue.wav"), "wb") as track:
        track.setparams(
            (1, dubbing.FRAME_BYTES, dubbing.SAMPLE_RATE, 0, "NONE", "not compressed")
        )
        for idx, cue in enumerate(cues):
            check()
            text = cue["target_text"]
            signature = _take_key(cue, voice, rate)
            take = snapshot["takes"].get(signature)
            if take:
                with Session(get_engine()) as session:
                    record = session.get(ExportRecord, UUID(take))
                    if (
                        record is None
                        or record.job_id != job.parent_job_id
                        or not Path(record.storage_path).is_file()
                    ):
                        raise JobError(
                            "ERR_DUB_TAKE_NOT_FOUND",
                            "A selected dubbing take is unavailable. Submit again.",
                        )
                    clip = directory / "take.wav"
                    shutil.copyfile(record.storage_path, clip)
                hit = True
            else:
                try:
                    clip, hit = dubbing.synthesize_clip(
                        text,
                        cache_dir=cache_dir,
                        provider=provider,
                        voice=voice,
                        rate=rate,
                        directory=directory,
                        check=check,
                    )
                except JobError as error:
                    cue_number = f"#{cue['position'] + 1}.{cue['part'] + 1}"
                    raise JobError(
                        error.code,
                        f"Cue {cue_number}: {error}",
                        retryable=error.retryable,
                    ) from error
            hits += int(hit)
            calls += int(not hit)
            total_chars += len(text) if not hit else 0
            start = cue["start_ms"] * frame_per_ms
            upper_ms = min(
                source_duration,
                cues[idx + 1]["start_ms"] if idx + 1 < len(cues) else source_duration,
            )
            try:
                fitted, actual, tempo = dubbing.fit_clip(
                    clip, upper_ms * frame_per_ms - start, directory, check
                )
            except JobError as error:
                if error.code != "ERR_DUB_TIMING":
                    raise
                raise JobError(
                    error.code, f"Cue #{cue['position'] + 1}.{cue['part'] + 1}: {error}"
                ) from error
            dubbing.write_silence(track, start - cursor_frames)
            with wave.open(str(fitted), "rb") as audio:
                while chunk := audio.readframes(dubbing.SAMPLE_RATE):
                    track.writeframesraw(chunk)
            cursor_frames = start + actual
            aligned.append(
                {
                    **cue,
                    "end_ms": (cursor_frames + frame_per_ms - 1) // frame_per_ms,
                    "audio_frames": actual,
                    "tempo": round(tempo, 4),
                }
            )
            progress = 5 + (idx + 1) * 30 // len(cues)
            if progress > recorded_progress:
                jobs.update_progress(lease, progress)
                recorded_progress = progress
        dubbing.write_silence(track, source_duration * frame_per_ms - cursor_frames)
    return aligned, {
        "tts_calls": calls,
        "tts_cache_hits": hits,
        "tts_characters": total_chars,
        "tts_provider": provider.name,
    }


def _render_video(
    directory: Path, job: Job, asset: MediaAsset, check, lease: Lease
) -> tuple[dict, list[tuple[str, str, str, dict]]]:
    snapshot = job.input_snapshot
    source = Path(asset.storage_path).resolve()
    if not source.is_file() or _checksum(source) != snapshot["asset_sha256"]:
        raise JobError(
            "ERR_MEDIA_MISSING", "The frozen video source is missing or changed."
        )
    media = probe_media(source)
    duration = media["duration_ms"]
    if media["kind"] != "video" or not duration:
        raise JobError(
            "ERR_VIDEO_RENDER",
            "A readable source video with a known duration is required.",
        )
    cues = snapshot["cues"]
    if any(cue["end_ms"] > duration for cue in cues):
        raise JobError(
            "ERR_SUBTITLE_QUALITY", "A subtitle cue extends beyond the source video."
        )
    dubbed = snapshot["mode"] == "dub"
    started = monotonic()
    metrics = {}
    outputs = []
    if dubbed:
        cues, metrics = _write_dialogue(directory, job, duration, check, lease)
        metrics["tts_and_alignment_ms"] = round((monotonic() - started) * 1000)
        jobs.update_progress(lease, 36)
        (directory / "dub.srt").write_text(
            format_timeline(job.id, cues, "srt", target_only=True), encoding="utf-8"
        )
        outputs.append(
            (
                "dub.srt",
                "srt",
                ".dub.srt",
                {
                    "audio_timings": [
                        {
                            key: c[key]
                            for key in (
                                "segment_id",
                                "part",
                                "start_ms",
                                "end_ms",
                                "audio_frames",
                                "tempo",
                            )
                        }
                        for c in cues
                    ]
                },
            )
        )
    (directory / "captions.ass").write_text(
        format_timeline(job.id, cues, "ass", target_only=dubbed), encoding="utf-8"
    )
    args = [*VIDEO_INPUT_ARGS, "-i", str(source)]
    if dubbed:
        args.extend(["-i", "dialogue.wav"])
    args.extend(
        [
            "-map",
            "0:v:0",
            "-vf",
            "scale=ceil(iw/2)*2:ceil(ih/2)*2,ass=filename=captions.ass",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "21",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            "-map_metadata",
            "-1",
        ]
    )
    if not dubbed:
        args.extend(["-map", "0:a:0"])
    elif snapshot["mix"] == "duck":
        args.extend(
            [
                "-filter_complex",
                (
                    "[0:a:0]volume=0.2[original];[1:a:0]volume=0.9[voice];"
                    "[voice][original]amix=inputs=2:duration=first:normalize=0,"
                    "alimiter=limit=0.95:level=false:latency=true[mixed]"
                ),
                "-map",
                "[mixed]",
            ]
        )
    else:
        args.extend(
            ["-map", "1:a:0", "-af", "alimiter=limit=0.95:level=false:latency=true"]
        )
    args.extend(["output.mp4"])
    start_progress = 36 if dubbed else 5
    last_progress = start_progress

    def progress(output_ms: int) -> None:
        nonlocal last_progress
        value = min(94, start_progress + output_ms * (94 - start_progress) // duration)
        if value > last_progress:
            jobs.update_progress(lease, value)
            last_progress = value

    render_started = monotonic()
    run_render_tool(args, directory, check, progress)
    rendered = probe_media(directory / "output.mp4")
    codecs = {row["codec_type"]: row["codec_name"] for row in rendered["streams"]}
    actual_duration = rendered["duration_ms"]
    if (
        codecs.get("video") != "h264"
        or codecs.get("audio") != "aac"
        or not actual_duration
        or abs(actual_duration - duration) > 200
    ):
        raise JobError(
            "ERR_VIDEO_RENDER", "The output streams or duration failed validation."
        )
    metrics.update(
        {
            "duration_ms": actual_duration,
            "render_ms": round((monotonic() - render_started) * 1000),
        }
    )
    outputs.insert(
        0, ("output.mp4", "mp4", ".dub.mp4" if dubbed else ".bilingual.mp4", {})
    )
    return metrics, outputs


def _render_clip(
    directory: Path, job: Job, check
) -> tuple[dict, list[tuple[str, str, str, dict]]]:
    snapshot = job.input_snapshot
    cue = snapshot["cues"][0]
    text, voice, rate = cue["target_text"], snapshot["voice"], snapshot["rate"]
    clip, hit = dubbing.synthesize_clip(
        text,
        cache_dir=settings.data_dir / "tts-cache" / str(job.team_id),
        provider=get_tts_provider(),
        voice=voice,
        rate=rate,
        directory=directory,
        check=check,
        force=snapshot["regenerate"],
    )
    frames = dubbing.wav_frames(clip)
    duration = round(frames * 1000 / dubbing.SAMPLE_RATE)
    meta = {
        "cue_id": cue["id"],
        "segment_id": cue["segment_id"],
        "take_key": _take_key(cue, voice, rate),
        "regenerate": snapshot["regenerate"],
        "duration_ms": duration,
    }
    return {
        "duration_ms": duration,
        "tts_calls": int(not hit),
        "tts_cache_hits": int(hit),
        "tts_characters": len(text) if not hit else 0,
    }, [
        (clip.name, "wav", f".cue-{cue['position'] + 1}-{cue['part'] + 1}.wav", meta),
    ]


def _publish(
    directory: Path,
    initial: Job,
    asset: MediaAsset,
    lease: Lease,
    outputs: list,
    metrics: dict,
) -> None:
    spec = initial.input_snapshot
    parent_id = initial.parent_job_id
    dest = exports._exports_dir(parent_id)
    dest.mkdir(parents=True, exist_ok=True)
    records = []
    created_at = now_ms()
    formats = {**exports.EXPORT_MIME_TYPES, "mp4": "video/mp4", "wav": "audio/wav"}
    for temp_name, fmt, suffix, meta in outputs:
        path = directory / temp_name
        export_id = uuid4()
        records.append(
            (
                path,
                ExportRecord(
                    id=export_id,
                    job_id=parent_id,
                    format=fmt,
                    mime_type=formats[fmt],
                    filename=f"{exports._safe_stem(asset.filename)}.{spec['lang']}{suffix}",
                    storage_path=str(dest / f"render-{export_id}.{fmt}"),
                    size_bytes=path.stat().st_size,
                    sha256=_checksum(path),
                    created_at=created_at,
                    expires_at=created_at + settings.export_ttl_seconds * 1000,
                    options={
                        **{
                            key: spec[key]
                            for key in (
                                "mode",
                                "lang",
                                "subtitle_version",
                                "revision_version",
                                "include_speakers",
                                "voice",
                                "rate",
                                "mix",
                            )
                        },
                        "render_job_id": str(initial.id),
                        "asset_sha256": spec["asset_sha256"],
                        "bilingual": spec["mode"] == "subtitles",
                        **meta,
                    },
                ),
            )
        )
    moved = []
    try:
        with write_session(get_engine()) as session:
            job = jobs.leased_job(session, lease)
            source = session.get(Job, parent_id)
            if (
                source is None
                or source.team_id != job.team_id
                or source.asset_id != job.asset_id
            ):
                raise JobError(
                    "ERR_JOB_NOT_FOUND", "The source job is no longer available."
                )
            for path, record in records:
                os.replace(path, record.storage_path)
                moved.append(Path(record.storage_path))
                session.add(record)
            job.input_snapshot = {
                **spec,
                "results": [str(record.id) for _, record in records],
            }
            jobs.finish_stage(session, job, JobStatus.DONE, metrics=metrics)
    except BaseException:
        for path in moved:
            path.unlink(missing_ok=True)
        raise


def execute(lease: Lease, initial: Job, asset: MediaAsset | None) -> None:
    if not asset or asset.team_id != initial.team_id:
        raise JobError(
            "ERR_MEDIA_MISSING", "The video source is unavailable in this workspace."
        )

    def check() -> None:
        with Session(get_engine()) as session:
            jobs.leased_job(session, lease)

    slots = _render_slots()
    while not slots.acquire(timeout=0.25):
        check()
    started = monotonic()
    try:
        check()
        root = settings.data_dir.resolve() / "render-work"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=f"{lease.job_id}-{lease.token}-", dir=root
        ) as work:
            directory = Path(work)
            if initial.input_snapshot["mode"] == "clip":
                metrics, outputs = _render_clip(directory, initial, check)
            else:
                metrics, outputs = _render_video(
                    directory, initial, asset, check, lease
                )
            metrics["elapsed_ms"] = round((monotonic() - started) * 1000)
            _publish(directory, initial, asset, lease, outputs, metrics)
    finally:
        slots.release()


def sweep_render_files() -> None:
    data = settings.data_dir.resolve()
    cutoff = now_ms() / 1000 - max(3600, settings.job_attempt_timeout_seconds)
    with Session(get_engine()) as session:
        exports_paths = set(session.exec(select(ExportRecord.storage_path)))
        for path in (data / "exports").glob("*/render-*"):
            try:
                if str(path) not in exports_paths and path.stat().st_mtime < cutoff:
                    path.unlink()
            except FileNotFoundError:
                continue
        for path in (data / "render-work").glob("*"):
            try:
                if path.is_dir() and path.stat().st_mtime < cutoff:
                    shutil.rmtree(path)
            except FileNotFoundError:
                continue
        cache_cutoff = now_ms() / 1000 - settings.export_ttl_seconds
        for path in (data / "tts-cache").glob("*/*.wav"):
            try:
                if path.stat().st_mtime < cache_cutoff:
                    path.unlink()
            except FileNotFoundError:
                continue
