import json
import logging
import shutil
import tempfile
import wave
from pathlib import Path

from sqlalchemy import delete
from sqlmodel import Session, select

from .. import diarization
from ..config import settings
from ..db.jobs import (
    Job,
    JobStatus,
    JobType,
    Lease,
    MediaAsset,
    Speaker,
    TranscriptRevision,
    TranscriptSegment,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..models import Meeting, MeetingChunk
from ..observability import capture_failure, log_context
from ..providers.asr import get_asr_provider
from ..providers.llm import LLMError, get_llm_provider
from ..services import jobs
from ..services import segments as segment_service
from ..services import terminology as terminology_service
from ..services import translations as translation_service
from ..services import video_exports
from ..services.assets import job_workspace
from ..services.job_state import JobError, LeaseLost
from ..services.summaries import (
    TOO_BRIEF,
    build_summary_prompt,
    generate_title_for_meeting,
    transcript_too_brief,
)
from ..services.usage import usage_scope
from .media import extract_audio, probe_media, run_media_tool
from .segmenter import segment_transcript
from .timestamps import normalize_segments, window_frame_count

LOGGER = logging.getLogger(__name__)


def _ingest(lease: Lease, asset: MediaAsset, workdir: Path) -> None:
    source = Path(asset.storage_path)
    info = probe_media(source)
    workdir.mkdir(parents=True, exist_ok=True)
    output = workdir / f"audio-{lease.token}.wav"
    try:
        frames = extract_audio(source, output)
        with write_session(get_engine()) as session:
            job = jobs.leased_job(session, lease)
            asset = session.get(MediaAsset, job.asset_id)
            info["duration_ms"] = frames * 1000 // jobs.SAMPLE_RATE
            asset.media_info = info
            asset.updated_at = now_ms()
            job.audio_path = str(output)
            job.audio_frames = frames
            session.add(asset)
            jobs.finish_stage(session, job, JobStatus.TRANSCRIBING, metrics=info)
    except BaseException:
        output.unlink(missing_ok=True)
        raise


def _transcribe(lease: Lease, initial: Job, workdir: Path) -> None:
    if not initial.audio_path or not Path(initial.audio_path).is_file():
        raise JobError(
            "ERR_MEDIA_MISSING", "The extracted audio checkpoint is unavailable."
        )
    start = initial.next_frame
    size = settings.asr_window_seconds * jobs.SAMPLE_RATE
    with tempfile.TemporaryDirectory(dir=workdir, prefix="asr-") as directory:
        sample = Path(directory) / "window.wav"
        with wave.open(initial.audio_path, "rb") as wav:
            while start < initial.audio_frames:
                with Session(get_engine()) as session:
                    jobs.leased_job(session, lease)
                wav.setpos(start)
                pcm = wav.readframes(size)
                frames = window_frame_count(pcm, size)
                if frames <= 0:
                    raise JobError(
                        "ERR_MEDIA_UNREADABLE",
                        "The extracted audio checkpoint is incomplete.",
                    )
                with wave.open(str(sample), "wb") as window:
                    window.setparams(wav.getparams())
                    window.writeframes(pcm[: frames * 2])
                result = get_asr_provider().transcribe(
                    sample, language=initial.language, word_timestamps=True
                )
                rows = normalize_segments(result.segments, start, frames)
                start += frames
                with write_session(get_engine()) as session:
                    job = jobs.leased_job(session, lease)
                    jobs.record_window(session, job, rows, start)

    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        if not job.segment_count:
            raise JobError("ERR_ASR_NO_SPEECH", "No speech was found in the audio.")
        jobs.finish_stage(
            session, job, JobStatus.DIARIZING, metrics={"segments": job.segment_count}
        )


def _rows(session: Session, job_id) -> list[TranscriptSegment]:
    return list(
        session.exec(
            select(TranscriptSegment)
            .where(
                TranscriptSegment.job_id == job_id,
            )
            .order_by(TranscriptSegment.position)
        )
    )


def _formatted_text(rows: list[TranscriptSegment], labels: dict[int, str]) -> str:
    if not labels:
        return " ".join(row.text for row in rows)
    blocks: list[str] = []
    current_label = None
    for row in rows:
        label = labels.get(row.speaker_id, "Unknown speaker")
        if label == current_label:
            blocks[-1] += " " + row.text
        else:
            blocks.append(f"{label}: {row.text}")
            current_label = label
    return "\n".join(blocks)


def _diarize(lease: Lease, initial: Job, asset: MediaAsset, workdir: Path) -> None:
    turns, count = [], 0
    if (
        diarization.is_enabled()
        and initial.audio_frames
        <= settings.diarization_max_audio_seconds * jobs.SAMPLE_RATE
    ):
        try:
            with tempfile.TemporaryDirectory(
                dir=workdir, prefix="speakers-"
            ) as directory:
                raw = Path(directory) / "audio.f32"
                run_media_tool(
                    [
                        "ffmpeg",
                        "-nostdin",
                        "-v",
                        "error",
                        "-i",
                        initial.audio_path,
                        "-f",
                        "f32le",
                        "-c:a",
                        "pcm_f32le",
                        str(raw),
                    ]
                )
                turns, count = diarization.diarize_file(raw)
        except Exception:
            LOGGER.exception(
                "Speaker separation failed for job %s; keeping the timed transcript",
                initial.id,
            )

    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        rows = _rows(session, job.id)
        labels = {}
        if count:
            speakers = {
                i: Speaker(job_id=job.id, label=f"Speaker {i}")
                for i in range(1, count + 1)
            }
            session.add_all(speakers.values())
            session.flush()
            labels = {speaker.id: speaker.label for speaker in speakers.values()}
            for row in rows:
                number = diarization.speaker_for(
                    row.start_ms / 1000, row.end_ms / 1000, turns
                )
                if number:
                    row.speaker_id = speakers[number].id
                    session.add(row)
        if job.meeting_id:
            meeting = session.get(Meeting, job.meeting_id)
            meeting.transcript_text = _formatted_text(rows, labels)
            meeting.word_count = len(meeting.transcript_text.split())
            meeting.duration_seconds = round(job.audio_frames / jobs.SAMPLE_RATE)
            meeting.speaker_count = count or None
            meeting.diarization_attempted = diarization.is_enabled()
            session.add(
                MeetingChunk(
                    meeting_id=job.meeting_id,
                    chunk_index=0,
                    path=asset.storage_path,
                    text=" ".join(row.text for row in rows),
                    audio_seconds=job.audio_frames / jobs.SAMPLE_RATE,
                    segments_json=json.dumps(
                        [
                            {
                                "start": row.start_ms / 1000,
                                "end": row.end_ms / 1000,
                                "text": row.text,
                            }
                            for row in rows
                        ],
                        ensure_ascii=False,
                    ),
                )
            )
            session.add(meeting)
        jobs.finish_stage(
            session,
            job,
            JobStatus.SEGMENTING,
            skipped=not count,
            metrics={"speakers": count},
        )


def _segment(lease: Lease, initial: Job) -> None:
    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        asr_rev = session.exec(
            select(TranscriptRevision).where(
                TranscriptRevision.job_id == job.id,
                TranscriptRevision.version == 1,
            )
        ).first()
        if asr_rev is None:
            asr_rev = segment_service.record_revision(
                session,
                job,
                source="asr",
                note="Raw ASR output",
                parent_version=None,
                use_latest_as_parent=False,
            )
        speakers_by_label = {
            sp.label: sp.id
            for sp in session.exec(select(Speaker).where(Speaker.job_id == job.id))
            if sp.id is not None
        }
        raw_segments = [
            {
                "start_ms": int(seg["start_ms"]),
                "end_ms": int(seg["end_ms"]),
                "text": seg["text"],
                "words": list(seg.get("words") or []),
                "speaker_id": speakers_by_label.get(seg.get("speaker_label"))
                if seg.get("speaker_label")
                else None,
            }
            for seg in (asr_rev.snapshot.get("segments") or [])
        ]
        media_duration_ms = (
            job.audio_frames * 1000 // jobs.SAMPLE_RATE
            if job.audio_frames
            else max((int(s["end_ms"]) for s in raw_segments), default=0)
        )

    llm_provider = get_llm_provider() if settings.segment_llm_enabled else None
    segmented_rows, seg_metrics = segment_transcript(
        raw_segments,
        media_duration_ms=media_duration_ms,
        llm_provider=llm_provider,
        pause_ms=settings.segment_pause_ms,
        min_duration_ms=settings.subtitle_min_duration_ms,
        max_duration_ms=settings.subtitle_max_duration_ms,
        cjk_line_chars=settings.subtitle_cjk_line_chars,
        latin_line_chars=settings.subtitle_latin_line_chars,
        max_lines=settings.subtitle_max_lines,
    )

    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        if segmented_rows:
            session.exec(
                delete(TranscriptSegment).where(TranscriptSegment.job_id == job.id)
            )
            session.flush()
            for position, row in enumerate(segmented_rows):
                session.add(
                    TranscriptSegment(
                        job_id=job.id,
                        position=position,
                        start_ms=row["start_ms"],
                        end_ms=row["end_ms"],
                        text=row["text"],
                        lines=row["lines"],
                        words=row["words"],
                        speaker_id=row["speaker_id"],
                        timing_overflow=row["timing_overflow"],
                    )
                )
            job.segment_count = len(segmented_rows)
            session.add(job)
            session.flush()
            segment_service.sync_meeting_transcript(session, job)
        segment_service.record_revision(
            session,
            job,
            source="segmenter",
            note="Two-level segmentation and alignment",
            parent_version=1,
            use_latest_as_parent=False,
        )
        jobs.finish_stage(
            session,
            job,
            JobStatus.TRANSLATING,
            skipped=not segmented_rows,
            metrics=seg_metrics,
        )


def _translate_stage(lease: Lease, initial: Job) -> bool:
    targets = [lang.strip().lower() for lang in (initial.target_langs or []) if lang.strip()]
    wants_translate = bool(targets) and initial.segment_count > 0
    metrics: dict[str, object] = {"languages": targets}
    if wants_translate:
        provider = get_llm_provider()
        draft, paused = terminology_service.prepare_job_terminology_in_pipeline(
            lease, initial, llm_provider=provider
        )
        if paused:
            return True
        total_segments = 0
        total_failed = 0
        total_expected_terms = 0
        total_hit_terms = 0
        for lang in targets:
            with Session(get_engine()) as session:
                jobs.leased_job(session, lease)
            result = translation_service.translate_job(
                initial.id,
                target_lang=lang,
                llm_provider=provider,
                allow_running=True,
                lease=lease,
            )
            total_segments += result["total"]
            total_failed += result["failed"]
            total_expected_terms += result["expected_terms"]
            total_hit_terms += result["hit_terms"]
        metrics = {
            "languages": targets,
            "segments": total_segments,
            "failed": total_failed,
            "expected_terms": total_expected_terms,
            "hit_terms": total_hit_terms,
            "consistency_rate": round(total_hit_terms / total_expected_terms, 4)
            if total_expected_terms
            else 1.0,
            "summary_degraded": bool(draft.summary_degraded),
            "terminology_snapshot_version": draft.snapshot_version,
        }
    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        jobs.finish_stage(
            session,
            job,
            JobStatus.SUMMARIZING,
            skipped=not wants_translate,
            metrics=metrics,
        )
    return False


def _summarize(lease: Lease, initial: Job) -> None:
    summary = title = None
    wants_summary = initial.type == JobType.MEETING
    if wants_summary:
        with Session(get_engine()) as session:
            job = jobs.leased_job(session, lease)
            meeting = session.get(Meeting, job.meeting_id) if job.meeting_id else None
            if meeting and meeting.transcript_text:
                transcript = meeting.transcript_text
            else:
                labels = {
                    speaker.id: speaker.label
                    for speaker in session.exec(
                        select(Speaker).where(Speaker.job_id == job.id)
                    )
                }
                transcript = _formatted_text(_rows(session, job.id), labels)
            prompt, _, _ = build_summary_prompt(
                transcript,
                meeting.summary_length if meeting else "briefing",
                meeting.summary_language_mode if meeting else "auto",
                meeting.summary_custom_language if meeting else None,
                meeting.context if meeting else None,
                meeting.started_at.strftime("%Y-%m-%d") if meeting else None,
                round(job.audio_frames / jobs.SAMPLE_RATE),
            )
        if transcript_too_brief(transcript):
            summary = TOO_BRIEF
        else:
            try:
                summary = get_llm_provider().chat(
                    [{"role": "user", "content": prompt}], max_tokens=8192
                )
            except LLMError as exc:
                raise JobError(
                    "ERR_LLM_SUMMARY", str(exc), retryable=exc.retryable
                ) from exc
            title = generate_title_for_meeting(summary, transcript) or None
    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, lease)
        job.summary_markdown = summary
        job.title = title
        if job.meeting_id:
            meeting = session.get(Meeting, job.meeting_id)
            meeting.summary_markdown = summary
            if title and meeting.title.startswith(("Recording ", "Transcription of ")):
                meeting.title = title
            session.add(meeting)
        jobs.finish_stage(session, job, JobStatus.DONE, skipped=not wants_summary)


def run_job(lease: Lease) -> None:
    with log_context(trace_id=lease.trace_id, job_id=lease.job_id):
        _run_job(lease)


def _run_job(lease: Lease) -> None:
    workdir: Path | None = None
    meeting_id = None
    try:
        while True:
            with Session(get_engine()) as session:
                job = jobs.leased_job(session, lease)
                asset = session.get(MediaAsset, job.asset_id)
            meeting_id = job.meeting_id
            workdir = job_workspace(job.id, meeting_id)
            with log_context(stage=job.stage.value):
                if job.type == JobType.TRANSLATE:
                    LOGGER.info("Derived translation stage started", extra={"attempt": job.attempts})
                    translation_service.execute_translation_operation(lease, job)
                    return
                if job.type == JobType.RENDER:
                    with usage_scope(job.team_id, job.stage.value, job_id=job.id):
                        video_exports.execute(lease, job, asset)
                    return
                with usage_scope(job.team_id, job.stage.value, job_id=job.id, meeting_id=meeting_id):
                    LOGGER.info("Stage started", extra={"attempt": job.attempts})
                    if job.stage == JobStatus.INGESTING:
                        _ingest(lease, asset, workdir)
                    elif job.stage == JobStatus.TRANSCRIBING:
                        _transcribe(lease, job, workdir)
                    elif job.stage == JobStatus.DIARIZING:
                        _diarize(lease, job, asset, workdir)
                    elif job.stage == JobStatus.SEGMENTING:
                        _segment(lease, job)
                    elif job.stage == JobStatus.TRANSLATING:
                        if _translate_stage(lease, job):
                            return
                    elif job.stage == JobStatus.SUMMARIZING:
                        _summarize(lease, job)
                        return
    except LeaseLost:
        if workdir and meeting_id:
            with Session(get_engine()) as session:
                deleted = session.get(Job, lease.job_id) is None
            if deleted:
                shutil.rmtree(workdir, ignore_errors=True)
    except JobError as exc:
        LOGGER.warning("Job %s failed with %s", lease.job_id, exc.code)
        jobs.fail(lease, exc)
    except Exception as error:
        LOGGER.exception("Job failed unexpectedly")
        capture_failure(error)
        jobs.fail(
            lease,
            JobError("ERR_JOB_INTERNAL", "The worker could not complete this stage."),
        )
