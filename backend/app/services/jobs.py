from datetime import UTC, datetime
from hashlib import sha256
from typing import BinaryIO
from uuid import UUID, uuid4

from sqlmodel import Session, col, select

from ..config import settings
from ..db.jobs import (
    RUNNING,
    TERMINAL,
    Glossary,
    Job,
    JobEvent,
    JobStage,
    JobStatus,
    JobType,
    Lease,
    MediaAsset,
    Speaker,
    TerminologyDraft,
    TranscriptRevision,
    TranscriptSegment,
    now_ms,
)
from ..db.session import get_engine, write_session
from ..db.tenant import LEGACY_TEAM_ID
from ..models import Meeting
from ..observability import trace_id
from .assets import discard_upload, store_upload
from .job_state import JobConflict, JobError, LeaseLost, check_transition
from .queue import queue

SAMPLE_RATE = 16_000
BASE_PROGRESS = {
    JobStatus.INGESTING: 1,
    JobStatus.TRANSCRIBING: 10,
    JobStatus.DIARIZING: 74,
    JobStatus.SEGMENTING: 84,
    JobStatus.REVIEWING: 88,
    JobStatus.TRANSLATING: 90,
    JobStatus.SUMMARIZING: 95,
    JobStatus.RENDERING: 5,
    JobStatus.DONE: 100,
}


def job_snapshot(job: Job) -> dict:
    render = (job.input_snapshot or {}) if job.type == JobType.RENDER else {}
    return {
        "id": str(job.id),
        "parent_job_id": str(job.parent_job_id) if job.parent_job_id else None,
        "trace_id": job.trace_id,
        "asset_id": str(job.asset_id),
        "meeting_id": str(job.meeting_id) if job.meeting_id else None,
        "type": job.type.value,
        "render_mode": render.get("mode"),
        "export_ids": render.get("results") or [],
        "language": job.language,
        "target_langs": list(job.target_langs or []),
        "glossary_id": str(job.glossary_id) if job.glossary_id else None,
        "terminology_review": bool(job.terminology_review),
        "status": job.status.value,
        "stage": job.stage.value,
        "progress": job.progress,
        "revision": job.revision,
        "attempts": job.attempts,
        "created_at": job.created_at,
        "updated_at": job.updated_at,
        "error_code": job.error_code,
        "error_message": job.error_message,
        "duration_ms": (job.audio_frames * 1000 // SAMPLE_RATE)
        if job.audio_frames
        else None,
        "segment_count": job.segment_count,
        "title": job.title,
    }


def _emit(session: Session, job: Job) -> None:
    job.updated_at = now_ms()
    job.revision += 1
    session.add(job)
    session.add(
        JobEvent(job_id=job.id, revision=job.revision, payload=job_snapshot(job))
    )


def _lookup(session: Session, job_id: UUID) -> Job:
    job = session.get(Job, job_id)
    if job is None:
        raise JobError("ERR_JOB_NOT_FOUND", "Job not found.")
    return job


def _project_meeting(session: Session, job: Job) -> Meeting | None:
    if job.meeting_id is None:
        return None
    meeting = session.get(Meeting, job.meeting_id)
    if meeting is None:
        return None
    meeting.processing_total = 4
    meeting.final_received = True
    meeting.expected_chunks = 1
    meeting.received_chunks = 1
    meeting.last_activity = datetime.now(UTC).replace(tzinfo=None)
    meeting.summary_task_queued = True
    meeting.done = job.status in TERMINAL
    meeting.processing_stage = (
        None
        if meeting.done
        else (
            "reviewing"
            if job.status == JobStatus.REVIEWING
            else (
                "transcribing"
                if job.stage == JobStatus.INGESTING
                else job.stage.value.lower()
            )
        )
    )
    if job.status in (JobStatus.FAILED, JobStatus.CANCELED):
        meeting.summary_markdown = "Error: " + (job.error_message or job.status.value)
    elif job.status not in TERMINAL:
        meeting.summary_markdown = None
    session.add(meeting)
    return meeting


def _insert_job(
    session: Session,
    asset: MediaAsset,
    job_type: JobType,
    language: str | None,
    target_langs: list[str] | None = None,
    glossary_id: UUID | None = None,
    terminology_review: bool = False,
) -> tuple[Job, bool]:
    normalized_targets = sorted({lang.strip().lower() for lang in (target_langs or []) if lang.strip()})
    if terminology_review and not normalized_targets:
        normalized_targets = ["en"]
    if normalized_targets or glossary_id is not None or terminology_review:
        raw = f"{asset.id}:{job_type.value}:{language or 'auto'}:{','.join(normalized_targets)}:{glossary_id or 'none'}"
        if terminology_review:
            raw = f"{raw}:review"
    else:
        raw = f"{asset.id}:{job_type.value}:{language or 'auto'}"
    key = sha256(raw.encode()).hexdigest()
    existing = session.exec(select(Job).where(Job.idempotency_key == key)).first()
    if existing:
        return existing, False
    job = Job(
        asset_id=asset.id,
        team_id=asset.team_id,
        meeting_id=asset.meeting_id,
        type=job_type,
        language=language,
        target_langs=normalized_targets,
        glossary_id=glossary_id,
        terminology_review=terminology_review,
        idempotency_key=key,
        trace_id=trace_id(),
    )
    session.add(job)
    session.flush()
    _project_meeting(session, job)
    _emit(session, job)
    return job, True


def upload_asset(file: BinaryIO, filename: str | None, *, team_id: UUID = LEGACY_TEAM_ID) -> MediaAsset:
    asset = store_upload(file, filename)
    asset.team_id = team_id
    try:
        with write_session(get_engine()) as session:
            session.add(asset)
    except BaseException:
        discard_upload(asset)
        raise
    return asset


def submit(
    asset_id: UUID,
    job_type: JobType,
    language: str | None,
    *,
    target_langs: list[str] | None = None,
    glossary_id: UUID | None = None,
    terminology_review: bool = False,
    team_id: UUID = LEGACY_TEAM_ID,
) -> tuple[dict, bool]:
    with write_session(get_engine()) as session:
        asset = session.get(MediaAsset, asset_id)
        if not asset or asset.team_id != team_id:
            raise JobError("ERR_ASSET_NOT_FOUND", "Media asset not found.")
        if asset.meeting_id:
            raise JobConflict("This asset belongs to an existing meeting job.")
        if glossary_id is not None:
            glossary = session.get(Glossary, glossary_id)
            if glossary is None or glossary.team_id != team_id:
                raise JobError("ERR_GLOSSARY_NOT_FOUND", "Glossary not found.")
        job, created = _insert_job(
            session,
            asset,
            job_type,
            language,
            target_langs=target_langs,
            glossary_id=glossary_id,
            terminology_review=terminology_review,
        )
        result = job_snapshot(job)
    if created:
        queue.publish(job.id)
    return result, created


def submit_meeting_upload(
    meeting_id: UUID, file: BinaryIO, filename: str | None, *, team_id: UUID = LEGACY_TEAM_ID
) -> dict:
    with Session(get_engine()) as session:
        meeting = session.get(Meeting, meeting_id)
        if meeting is None or meeting.team_id != team_id:
            raise JobError("ERR_MEETING_NOT_FOUND", "Meeting not found.")
    asset = store_upload(file, filename, meeting_id)
    asset.team_id = team_id
    try:
        with write_session(get_engine()) as session:
            meeting = session.get(Meeting, meeting_id)
            if not meeting or meeting.team_id != team_id:
                raise JobError("ERR_MEETING_NOT_FOUND", "Meeting not found.")
            existing = session.exec(
                select(Job).where(Job.meeting_id == meeting_id)
            ).first()
            if existing:
                existing_asset = session.get(MediaAsset, existing.asset_id)
                if existing_asset and existing_asset.sha256 == asset.sha256:
                    result = job_snapshot(existing)
                    discard_upload(asset)
                    return result
                raise JobConflict("This meeting already has an uploaded file.")
            if meeting.received_chunks or meeting.origin != "recorded":
                raise JobConflict(
                    "Create a new meeting to upload a complete media file."
                )
            session.add(asset)
            session.flush()
            job, _ = _insert_job(session, asset, JobType.MEETING, None)
            result = job_snapshot(job)
    except BaseException:
        discard_upload(asset)
        raise
    queue.publish(job.id)
    return result


def get_job(job_id: UUID) -> dict:
    with Session(get_engine()) as session:
        job = _lookup(session, job_id)
        asset = session.get(MediaAsset, job.asset_id)
        meeting = session.get(Meeting, job.meeting_id) if job.meeting_id else None
        stages = session.exec(
            select(JobStage).where(JobStage.job_id == job.id).order_by(JobStage.id)
        ).all()
        derived_rows = (
            session.exec(
                select(Job)
                .where(Job.parent_job_id == job.id)
                .order_by(Job.created_at.desc(), Job.id)
                .limit(25)
            ).all()
            if job.parent_job_id is None
            else []
        )
        term_draft = session.exec(
            select(TerminologyDraft).where(TerminologyDraft.job_id == job.id)
        ).first()
        terminology_summary = (
            {
                "state": term_draft.state,
                "version": term_draft.version,
                "snapshot_version": term_draft.snapshot_version,
                "candidate_count": len(term_draft.candidates or []),
                "summary_degraded": bool(term_draft.summary_degraded),
                "confirmed_at": term_draft.confirmed_at,
            }
            if term_draft is not None
            else None
        )
        return {
            **job_snapshot(job),
            "filename": asset.filename,
            "media_info": asset.media_info,
            "input_snapshot": job.input_snapshot,
            "summary_markdown": (
                meeting.summary_markdown if meeting and meeting.team_id == job.team_id else job.summary_markdown
            ),
            "terminology_summary": terminology_summary,
            "stages": [
                stage.model_dump(exclude={"id", "job_id"}, mode="json")
                for stage in stages
            ],
            "derived_jobs": [job_snapshot(d) for d in derived_rows],
        }


def get_asset(asset_id: UUID) -> dict:
    with Session(get_engine()) as session:
        asset = session.get(MediaAsset, asset_id)
        if asset is None:
            raise JobError("ERR_ASSET_NOT_FOUND", "Media asset not found.")
        return asset.model_dump(exclude={"storage_path"}, mode="json")


def list_jobs(
    status: JobStatus | None,
    offset: int,
    limit: int,
    *,
    team_id: UUID = LEGACY_TEAM_ID,
    parent_job_id: UUID | None = None,
) -> list[dict]:
    with Session(get_engine()) as session:
        query = (
            select(Job, MediaAsset.filename)
            .join(MediaAsset, Job.asset_id == MediaAsset.id)
            .where(Job.team_id == team_id)
        )
        if parent_job_id is None:
            query = query.where(col(Job.parent_job_id).is_(None))
        else:
            query = query.where(Job.parent_job_id == parent_job_id)
        if status:
            query = query.where(Job.status == status)
        rows = session.exec(
            query.order_by(Job.created_at.desc(), Job.id).offset(offset).limit(limit)
        )
        return [{**job_snapshot(job), "filename": filename} for job, filename in rows]


def find_meeting_job(session: Session, meeting_id: UUID) -> Job | None:
    return session.exec(select(Job).where(Job.meeting_id == meeting_id)).first()


def get_job_status(job_id: UUID) -> dict:
    with Session(get_engine()) as session:
        return job_snapshot(_lookup(session, job_id))


def events_after(job_id: UUID, cursor: int) -> list[dict]:
    with Session(get_engine()) as session:
        events = session.exec(
            select(JobEvent)
            .where(
                JobEvent.job_id == job_id,
                JobEvent.revision > cursor,
            )
            .order_by(JobEvent.revision)
            .limit(100)
        )
        return [event.payload for event in events]


def _stages(session: Session, job: Job) -> JobStage | None:
    return session.exec(
        select(JobStage).where(JobStage.job_id == job.id, JobStage.stage == job.stage)
    ).first()


def _start_stage(session: Session, job: Job) -> None:
    stage = _stages(session, job)
    if stage:
        stage.attempt += 1
        stage.status = "RUNNING"
        stage.started_at = now_ms()
        stage.finished_at = None
        stage.metrics = {}
    else:
        stage = JobStage(job_id=job.id, stage=job.stage)
    session.add(stage)


def _end_stage(
    session: Session, job: Job, status: str, metrics: dict | None = None
) -> None:
    stage = _stages(session, job)
    if stage:
        stage.status = status
        stage.finished_at = now_ms()
        stage.metrics = {
            **(metrics or {}),
            "elapsed_ms": stage.finished_at - stage.started_at,
        }
        session.add(stage)


def _move(job: Job, target: JobStatus) -> None:
    check_transition(job.status, target, job.stage, job_type=job.type)
    job.status = target


def _release(job: Job) -> None:
    job.lease_expires_at = None
    job.lease_token = None
    job.attempt_deadline = None


def claim(job_id: UUID) -> Lease | None:
    with write_session(get_engine()) as session:
        job = session.get(Job, job_id)
        if job is None or job.status != JobStatus.QUEUED:
            return None
        _move(job, job.stage)
        job.attempts += 1
        base_prog = 5 if job.type == JobType.TRANSLATE else BASE_PROGRESS[job.stage]
        job.progress = max(job.progress, base_prog)
        job.lease_token = uuid4()
        now = now_ms()
        job.attempt_deadline = now + settings.job_attempt_timeout_seconds * 1000
        job.lease_expires_at = min(
            job.attempt_deadline, now + settings.job_lease_seconds * 1000
        )
        job.error_code = job.error_message = None
        _start_stage(session, job)
        _project_meeting(session, job)
        _emit(session, job)
        return Lease(job.id, job.lease_token, job.trace_id)


def leased_job(session: Session, lease: Lease) -> Job:
    job = session.get(Job, lease.job_id)
    if (
        not job
        or job.status not in RUNNING
        or job.lease_token != lease.token
        or (job.lease_expires_at is None or job.lease_expires_at <= now_ms())
    ):
        raise LeaseLost()
    return job


def heartbeat(leases: list[Lease]) -> None:
    if not leases:
        return
    now = now_ms()
    new_expiry = now + settings.job_lease_seconds * 1000
    with write_session(get_engine()) as session:
        for lease in leases:
            job = session.get(Job, lease.job_id)
            if (
                job
                and job.lease_token == lease.token
                and job.status in RUNNING
                and job.lease_expires_at > now
            ):
                job.lease_expires_at = min(job.attempt_deadline, new_expiry)
                session.add(job)


def update_progress(lease: Lease, progress: int) -> None:
    with write_session(get_engine()) as session:
        job = leased_job(session, lease)
        if progress > job.progress:
            job.progress = min(progress, 99)
            _emit(session, job)


def queued_ids(limit: int) -> list[UUID]:
    with Session(get_engine()) as session:
        return list(
            session.exec(
                select(Job.id)
                .where(Job.status == JobStatus.QUEUED)
                .order_by(Job.updated_at, Job.id)
                .limit(limit)
            )
        )


def finish_stage(
    session: Session,
    job: Job,
    target: JobStatus,
    *,
    metrics: dict | None = None,
    skipped: bool = False,
) -> None:
    _end_stage(session, job, "SKIPPED" if skipped else "DONE", metrics)
    _move(job, target)
    job.progress = BASE_PROGRESS[target]
    if target == JobStatus.DONE:
        _release(job)
    else:
        job.stage = target
        _start_stage(session, job)
    _project_meeting(session, job)
    _emit(session, job)


def pause_for_review(
    session: Session, job: Job, *, metrics: dict | None = None
) -> None:
    stage = _stages(session, job)
    if stage:
        stage.status = "REVIEWING"
        stage.metrics = dict(metrics or {})
        session.add(stage)
    _move(job, JobStatus.REVIEWING)
    job.progress = BASE_PROGRESS[JobStatus.REVIEWING]
    _release(job)
    _project_meeting(session, job)
    _emit(session, job)


def resume_from_review(session: Session, job: Job) -> None:
    _move(job, JobStatus.QUEUED)
    job.attempts = 0
    job.error_code = job.error_message = None
    _project_meeting(session, job)
    _emit(session, job)


def _fail(session: Session, job: Job, error: JobError) -> bool:
    retry = error.retryable and job.attempts < settings.job_max_attempts
    _end_stage(session, job, "FAILED", {"error_code": error.code})
    _move(job, JobStatus.QUEUED if retry else JobStatus.FAILED)
    job.error_code = error.code
    job.error_message = str(error)
    _release(job)
    _project_meeting(session, job)
    _emit(session, job)
    return retry


def fail(lease: Lease, error: JobError) -> None:
    try:
        with write_session(get_engine()) as session:
            retry = _fail(session, leased_job(session, lease), error)
    except LeaseLost:
        return
    if retry:
        queue.publish(lease.job_id)


def recover_expired() -> None:
    with Session(get_engine()) as session:
        ids = list(
            session.exec(
                select(Job.id)
                .where(Job.status.in_(RUNNING), Job.lease_expires_at <= now_ms())
                .limit(100)
            )
        )
    for job_id in ids:
        with write_session(get_engine()) as session:
            job = session.get(Job, job_id)
            if not job or job.status not in RUNNING or job.lease_expires_at > now_ms():
                continue
            retry = _fail(
                session,
                job,
                JobError(
                    "ERR_JOB_TIMEOUT",
                    "The worker timed out before completing this stage.",
                    retryable=True,
                ),
            )
        if retry:
            queue.publish(job_id)


def cancel(job_id: UUID) -> dict:
    with write_session(get_engine()) as session:
        job = _lookup(session, job_id)
        if job.status == JobStatus.CANCELED:
            return job_snapshot(job)
        _move(job, JobStatus.CANCELED)
        _end_stage(session, job, "CANCELED")
        _release(job)
        job.error_code = "ERR_JOB_CANCELED"
        job.error_message = "Processing was canceled."
        _project_meeting(session, job)
        _emit(session, job)
        return job_snapshot(job)


def retry(job_id: UUID) -> dict:
    with write_session(get_engine()) as session:
        job = _lookup(session, job_id)
        if job.status == JobStatus.QUEUED:
            return job_snapshot(job)
        if job.status not in (JobStatus.FAILED, JobStatus.CANCELED):
            raise JobConflict("Only a failed or canceled job can be retried.")
        if job.error_code == "ERR_TRANSLATION_CONFLICT":
            raise JobConflict(
                "Source inputs changed concurrently. Refresh and submit a new translation operation."
            )
        _move(job, JobStatus.QUEUED)
        job.attempts = 0
        job.error_code = job.error_message = None
        _project_meeting(session, job)
        _emit(session, job)
        result = job_snapshot(job)
    queue.publish(job_id)
    return result


def segments(job_id: UUID, offset: int, limit: int) -> dict:
    with Session(get_engine()) as session:
        job = _lookup(session, job_id)
        query = (
            select(TranscriptSegment, Speaker.label)
            .outerjoin(Speaker, TranscriptSegment.speaker_id == Speaker.id)
            .where(TranscriptSegment.job_id == job_id)
            .order_by(TranscriptSegment.position)
        )
        rows = session.exec(query.offset(offset).limit(limit))
        items = [
            {
                **segment.model_dump(exclude={"job_id"}),
                "speaker_label": label,
            }
            for segment, label in rows
        ]
        speakers = [
            {"id": speaker.id, "label": speaker.label}
            for speaker in session.exec(
                select(Speaker).where(Speaker.job_id == job_id).order_by(Speaker.id)
            )
        ]
        latest_rev = session.exec(
            select(TranscriptRevision)
            .where(TranscriptRevision.job_id == job_id)
            .order_by(TranscriptRevision.version.desc())
            .limit(1)
        ).first()
        return {
            "items": items,
            "total": job.segment_count,
            "speakers": speakers,
            "current_version": latest_rev.version if latest_rev else 0,
            "can_undo": bool(latest_rev and latest_rev.parent_version is not None),
        }


def record_window(session: Session, job: Job, rows: list[dict], end_frame: int) -> None:
    for position, row in enumerate(rows, start=job.segment_count):
        session.add(TranscriptSegment(job_id=job.id, position=position, **row))
    job.segment_count += len(rows)
    job.next_frame = end_frame
    job.progress = min(74, 10 + end_frame * 64 // job.audio_frames)
    _emit(session, job)
