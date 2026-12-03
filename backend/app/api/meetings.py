from __future__ import annotations

import datetime as dt
import logging
import shutil
import uuid

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from sqlmodel import Session, func, select

from .. import tasks
from .access import EDITORS, Editor, Workspace
from .workspace_route import WorkspaceRoute
from ..config import settings
from ..db.session import get_engine
from ..models import (
    Feedback,
    Meeting,
    MeetingChunk,
    MeetingConfigUpdate,
    MeetingContextUpdate,
    MeetingCreate,
    MeetingMeta,
    MeetingStatus,
    MeetingSyncRequest,
    MeetingTitleUpdate,
    MeetingTombstone,
    MeetingTranslatePayload,
    RegeneratePayload,
    SummaryUpdate,
)
from ..pipeline.legacy import get_executor
from ..services.assets import meeting_directory
from ..services.jobs import find_meeting_job, submit_meeting_upload
from ..services.legacy_meetings import (
    _build_live_transcript,
    _entomb,
    _gone,
    _os_family,
    is_valid_summary_length,
)

router = APIRouter(route_class=WorkspaceRoute)
LOGGER = logging.getLogger(__name__)


@router.post("/api/meetings", response_model=MeetingStatus, status_code=201)
def create_meeting(body: MeetingCreate, request: Request, access: Editor):
    with Session(get_engine()) as db:
        if not is_valid_summary_length(body.summary_length):
            raise HTTPException(status_code=400, detail="Invalid summary_length value.")

        user_agent = _os_family(request.headers.get("user-agent"))
        mtg_data = body.model_dump()

        # Set defaults if not provided by client
        if body.summary_length is None:
            mtg_data["summary_length"] = "narrative"
        if body.summary_language_mode is None:
            mtg_data["summary_language_mode"] = "auto"

        mtg = Meeting(**mtg_data, user_agent=user_agent, team_id=access.team_id)
        db.add(mtg)
        db.commit()
        db.refresh(mtg)
        # For a new meeting, feedback is always empty
        meeting_status = MeetingStatus(
            **mtg.model_dump(), transcribed_chunks=0, feedback=[]
        )
        return meeting_status


@router.post("/api/chunks")
async def upload_chunk(
    access: Editor,
    meeting_id: uuid.UUID = Form(...),
    chunk_index: int = Form(...),
    file: UploadFile = File(...),
    is_final: bool = Form(False),
):
    if file.size is not None and file.size > settings.max_upload_bytes:
        raise HTTPException(413, "The recording chunk exceeds the upload limit.")
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == meeting_id, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(404, "Meeting not found")
        if find_meeting_job(db, meeting_id):
            raise HTTPException(409, "This meeting already has an uploaded file.")

        mtg_dir = meeting_directory(meeting_id)
        mtg_dir.mkdir(parents=True, exist_ok=True)

        chunk_path = mtg_dir / f"chunk_{chunk_index:03d}.webm"
        with chunk_path.open("wb") as f:
            shutil.copyfileobj(file.file, f)

        size_kb = chunk_path.stat().st_size / 1024
        LOGGER.info(
            "⬆️  chunk %d for %s (%.1f KB) final=%s. Queuing for transcription.",
            chunk_index,
            meeting_id,
            size_kb,
            is_final,
        )

        # If truly tiny (<0.1 KB), treat as signaling.
        if size_kb < 0.1:
            LOGGER.warning("⚠️  tiny chunk %d skipped", chunk_index)
            if is_final:
                mtg.final_received = True
                if mtg.expected_chunks is None:
                    mtg.expected_chunks = mtg.received_chunks
                db.add(mtg)
                db.commit()
                if not mtg.client_processing and not mtg.done:
                    transcribed_count = (
                        db.scalar(
                            select(func.count(MeetingChunk.id)).where(
                                MeetingChunk.meeting_id == meeting_id,
                                MeetingChunk.text.is_not(None),
                            )
                        )
                        or 0
                    )
                    if transcribed_count >= mtg.expected_chunks:
                        get_executor().submit(
                            tasks.generate_summary_only, str(meeting_id)
                        )
            return {"ok": True, "skipped": True}

        mc = db.exec(
            select(MeetingChunk).where(
                MeetingChunk.meeting_id == meeting_id,
                MeetingChunk.chunk_index == chunk_index,
            )
        ).first()
        if not mc:
            mc = MeetingChunk(
                meeting_id=meeting_id, chunk_index=chunk_index, path=str(chunk_path)
            )
        else:
            mc.path = str(chunk_path)
            # In on-device mode the browser may post a chunk's text before
            # its audio finishes uploading; that text must survive.
            if not mtg.client_processing:
                mc.text = None
        db.add(mc)

        mtg.received_chunks += 1
        mtg.last_activity = dt.datetime.utcnow()

        if mtg.done:
            LOGGER.warning(
                f"Meeting {meeting_id} was complete but received new chunk {chunk_index}. Resetting summary."
            )
            mtg.done = False
            mtg.summary_markdown = None

        if is_final:
            mtg.final_received = True
            if mtg.expected_chunks is None or mtg.expected_chunks < mtg.received_chunks:
                mtg.expected_chunks = mtg.received_chunks

        db.add(mtg)
        db.commit()
        client_processing = mtg.client_processing

    # On-device meetings are transcribed in the browser; the server only
    # keeps the audio (for retention and a possible server-side re-run).
    if not client_processing:
        get_executor().submit(
            tasks.process_transcription_and_summary,
            str(meeting_id),
            chunk_index,
            str(chunk_path.resolve()),
        )
    return {"ok": True, "skipped": False}


@router.get("/api/meetings", response_model=list[MeetingMeta])
def workspace_meetings(
    access: Workspace, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)
):
    with Session(get_engine()) as db:
        rows = db.exec(
            select(
                Meeting.id,
                Meeting.title,
                Meeting.started_at,
                Meeting.done,
                Meeting.expires_at,
                Meeting.duration_seconds,
            )
            .where(Meeting.team_id == access.team_id)
            .order_by(Meeting.started_at.desc(), Meeting.id)
            .offset(offset)
            .limit(limit)
        )
        return [
            MeetingMeta(
                id=row.id,
                title=row.title,
                started_at=row.started_at,
                status="complete" if row.done else "pending",
                expires_at=row.expires_at,
                duration_seconds=row.duration_seconds,
            )
            for row in rows
        ]


@router.post("/api/meetings/sync", response_model=list[MeetingMeta])
def sync_meetings_history(payload: MeetingSyncRequest, access: Workspace):
    """
    Receives a list of meeting IDs from a client and returns the latest
    metadata for only those meetings, ensuring privacy.
    """
    if not payload.ids:
        return []

    with Session(get_engine()) as db:
        meetings = db.exec(select(Meeting).where(Meeting.id.in_(payload.ids), Meeting.team_id == access.team_id)).all()

        history = []
        for mtg in meetings:
            history.append(
                MeetingMeta(
                    id=mtg.id,
                    title=mtg.title,
                    started_at=mtg.started_at,
                    status="complete" if mtg.done else "pending",
                    expires_at=mtg.expires_at,
                    duration_seconds=mtg.duration_seconds,
                )
            )

        # Meetings that have since been removed. Reported so a history list can
        # mark them without anyone having to open one to find out.
        found = {m.id for m in meetings}
        missing = [i for i in payload.ids if i not in found]
        if missing:
            for stone in db.exec(
                select(MeetingTombstone).where(MeetingTombstone.id.in_(missing), MeetingTombstone.team_id == access.team_id)
            ).all():
                history.append(
                    MeetingMeta(
                        id=stone.id,
                        title=stone.title,
                        started_at=stone.started_at,
                        status="gone",
                        reason=stone.reason,
                    )
                )
        return history


@router.get("/api/meetings/{mid}", response_model=MeetingStatus)
def get_meeting(mid: uuid.UUID, access: Workspace):
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            _gone(db, mid, access.team_id)
        now = dt.datetime.utcnow()
        if (
            access.role in EDITORS
            and not mtg.final_received
            and mtg.expected_chunks is None
            and (now - mtg.last_activity).total_seconds()
            > settings.inactivity_timeout_seconds
        ):
            mtg.final_received = True
            mtg.expected_chunks = mtg.received_chunks
            db.add(mtg)
            db.commit()
            db.refresh(mtg)

        transcribed_count = (
            db.scalar(
                select(func.count(MeetingChunk.id)).where(
                    MeetingChunk.meeting_id == mid, MeetingChunk.text.is_not(None)
                )
            )
            or 0
        )
        if (
            access.role in EDITORS
            and not mtg.done
            and not mtg.summary_task_queued
            and not mtg.summary_markdown
            and mtg.final_received
            and mtg.expected_chunks
            and transcribed_count >= mtg.expected_chunks
            # On-device meetings finish through /finalize, once the browser
            # has diarized. Until then every chunk having text means nothing.
            and not (mtg.client_processing and not mtg.transcript_text)
        ):
            get_executor().submit(tasks.generate_summary_only, str(mid))
            mtg.summary_task_queued = True
            db.add(mtg)
            db.commit()
            # commit() expires the instance, and model_dump() reads __dict__
            # without triggering a reload — so without this refresh the response
            # below is built from a half-empty dict and fails validation.
            db.refresh(mtg)

        data = mtg.model_dump()
        # Only assemble the live transcript while it is still needed. A finished
        # meeting used it nowhere, but paid for a scan of all its chunks on
        # every single fetch.
        data["transcript_text"] = (
            mtg.transcript_text if mtg.done else _build_live_transcript(db, mid)
        )
        data["transcribed_chunks"] = transcribed_count
        job = find_meeting_job(db, mid)
        data["job_id"] = job.id if job else None
        # Re-diarization needs the original audio, which older meetings may no
        # longer have. Cheap existence check only — this runs on every poll.
        data["can_rediarize"] = tasks.has_meeting_audio(db, mid)

        # Get existing feedback
        feedback_results = db.exec(
            select(Feedback.feedback_type).where(Feedback.meeting_id == mid)
        ).all()
        data["feedback"] = feedback_results

        return MeetingStatus(**data)


@router.post("/api/meetings/{mid}/upload", status_code=202)
def upload_full_recording(mid: uuid.UUID, access: Editor, file: UploadFile = File(...)):
    """Queue an uploaded recording and keep the existing meeting URL."""
    job = submit_meeting_upload(mid, file.file, file.filename, team_id=access.team_id)
    return {"ok": True, "job_id": job["id"]}


@router.post("/api/meetings/{mid}/rediarize", status_code=202)
def rediarize_meeting(mid: uuid.UUID, access: Editor):
    """
    Re-run transcription timings, diarization and the summary for a meeting.

    For recordings made before speaker labels existed, and after changing the
    diarization settings. Clearing `done` is what makes the UI poll and show
    progress; the worker restores it even on failure.
    """
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(404, "Meeting not found")

        if not tasks.meeting_audio_chunks(db, mid):
            raise HTTPException(
                409,
                "The audio for this meeting is no longer on disk, so speakers "
                "cannot be identified.",
            )

        if not mtg.done:
            # Already being processed; don't start a second pass over it.
            return {"ok": True, "already_running": True}

        mtg.done = False
        # Set so the status endpoint does not also queue a plain summary run.
        mtg.summary_task_queued = True
        # Reprocessing re-transcribes first, so three stages. Published now so
        # the first poll already knows, rather than after the worker starts.
        mtg.processing_stage = "transcribing"
        mtg.processing_total = 3
        db.add(mtg)
        db.commit()

    get_executor().submit(tasks.rediarize_meeting_in_worker, str(mid))
    LOGGER.info("♻️  Queued re-diarization for meeting %s", mid)
    return {"ok": True}


@router.delete("/api/meetings/{mid}", status_code=204)
def delete_meeting(mid: uuid.UUID, access: Editor):
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            # Already gone, by whatever route. Deleting twice is not an error.
            return Response(status_code=204)
        _entomb(db, mtg, "deleted")
    return Response(status_code=204)


@router.put("/api/meetings/{mid}/title", response_model=None)
async def update_meeting_title(mid: uuid.UUID, payload: MeetingTitleUpdate, access: Editor):
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")
        mtg.title = payload.title
        db.add(mtg)
        db.commit()
        db.refresh(mtg)
        return mtg.model_dump(exclude={"owner_hash"})


@router.put("/api/meetings/{mid}/context", status_code=200)
def update_meeting_context(mid: uuid.UUID, payload: MeetingContextUpdate, access: Editor):
    """Updates the context for an in-progress or existing meeting."""
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")

        mtg.context = payload.context
        mtg.last_activity = dt.datetime.utcnow()  # Update activity timestamp
        db.add(mtg)
        db.commit()
        LOGGER.info("Updated context for meeting %s", mid)
        return {"ok": True, "message": "Context updated"}


@router.put("/api/meetings/{mid}/config", response_model=None)
def update_meeting_config(mid: uuid.UUID, payload: MeetingConfigUpdate, access: Editor):
    """Updates the configuration of a meeting, like its summary length."""
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")

        updated = False
        if payload.summary_length and is_valid_summary_length(payload.summary_length):
            mtg.summary_length = payload.summary_length
            updated = True

        if payload.summary_language_mode:
            mtg.summary_language_mode = payload.summary_language_mode
            mtg.summary_custom_language = payload.summary_custom_language
            updated = True

        if updated:
            db.add(mtg)
            db.commit()
            db.refresh(mtg)
            LOGGER.info("Updated config for meeting %s", mid)

        return mtg.model_dump(exclude={"owner_hash"})


@router.post("/api/meetings/{mid}/heartbeat", status_code=200)
def heartbeat_meeting(mid: uuid.UUID, access: Editor):
    """Refreshes last_activity for a paused meeting to prevent janitor auto-finalization."""
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")
        mtg.last_activity = dt.datetime.utcnow()
        db.add(mtg)
        db.commit()
    return {"ok": True}


@router.post("/api/meetings/{mid}/regenerate", status_code=200)
def regenerate_meeting_summary(mid: uuid.UUID, payload: RegeneratePayload, access: Editor):
    """
    Resets a meeting's summary state, which will cause the frontend's
    polling to trigger a regeneration task. Can optionally update the
    desired summary length at the same time.
    """
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")

        # Update summary length if provided
        if payload.summary_length and is_valid_summary_length(payload.summary_length):
            mtg.summary_length = payload.summary_length
        elif not mtg.summary_length:
            mtg.summary_length = "narrative"

        # Update language settings if provided
        if payload.summary_language_mode:
            mtg.summary_language_mode = payload.summary_language_mode
            mtg.summary_custom_language = payload.summary_custom_language

        # Update context if provided (allows setting to "" or null)
        if payload.context is not None:
            mtg.context = payload.context

        # Reset the meeting state to indicate a new summary is needed
        mtg.done = False
        mtg.summary_markdown = None
        mtg.summary_task_queued = (
            False  # Set to false so the polling logic can set it to true
        )

        db.add(mtg)
        db.commit()
        LOGGER.info("Reset summary state for meeting %s to trigger regeneration.", mid)

        return {"ok": True, "message": "Regeneration will be triggered on next poll."}


@router.put("/api/meetings/{mid}/summary")
def update_summary(mid: uuid.UUID, body: SummaryUpdate, access: Editor):
    """Update a meeting's summary markdown directly."""
    with Session(get_engine()) as db:
        meeting = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not meeting:
            raise HTTPException(status_code=404, detail="Meeting not found")
        meeting.summary_markdown = body.content
        db.add(meeting)
        db.commit()
    return {"ok": True}


@router.post("/api/meetings/{mid}/translate", status_code=202)
def translate_meeting(mid: uuid.UUID, payload: MeetingTranslatePayload, access: Editor):
    """
    Triggers a translation of the meeting summary to a new language.
    """
    language_mode = payload.language_mode
    if language_mode not in ("auto", "english", "custom"):
        raise HTTPException(
            status_code=400, detail=f"Unknown language mode {language_mode!r}"
        )

    # Only 'custom' carries a language name; for 'auto' and 'english' the mode
    # itself decides, and older clients send the mode string here ("auto") —
    # which must never reach the translator as a language.
    custom_language = payload.target_language if language_mode == "custom" else None
    if language_mode == "custom" and not (custom_language or "").strip():
        raise HTTPException(
            status_code=400, detail="A custom language mode needs a target language."
        )

    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(status_code=404, detail="Meeting not found")

        mtg.summary_language_mode = language_mode
        mtg.summary_custom_language = custom_language
        mtg.done = False  # Mark as processing so the frontend polls for completion
        db.add(mtg)
        db.commit()

        get_executor().submit(
            tasks.translate_meeting_markdown, str(mid), language_mode, custom_language
        )
        LOGGER.info(
            "Queued translation task for meeting %s (mode=%s, language=%s)",
            mid,
            language_mode,
            custom_language or "auto-detected",
        )

    return {"ok": True, "message": "Translation task queued."}
