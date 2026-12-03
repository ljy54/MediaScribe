from __future__ import annotations

import datetime as dt
import json
import logging
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from sqlmodel import Session, select

from .. import diarization, tasks
from .. import prompts as P
from ..config import settings
from ..db.session import get_engine, write_session
from .access import Editor, Workspace
from .workspace_route import WorkspaceRoute
from ..models import (
    ChunkTranscriptUpdate,
    ClientFinalizePayload,
    Meeting,
    MeetingChunk,
    MeetingExport,
    MeetingTombstone,
    PublishPayload,
    PublishStatus,
    SummaryPromptOut,
)
from ..pipeline.legacy import get_executor
from ..services.legacy_meetings import (
    _build_live_transcript,
    _entomb,
    _gone,
    _hash_token,
    _os_family,
    is_valid_summary_length,
)

router = APIRouter(route_class=WorkspaceRoute)
LOGGER = logging.getLogger(__name__)


@router.get("/api/prompt-templates")
def get_prompt_templates():
    """
    The raw summary templates, so a meeting that never reaches this server can
    still be summarized from byte-for-byte the same prompt.

    A local meeting has no row here, which makes /summary-prompt impossible for
    it — that endpoint needs a transcript we are never given. Serving the
    templates instead keeps `prompts.py` the single source of truth while the
    formatting happens in the browser: the request carries no meeting data, no
    transcript, and no id.

    The browser caches the last successful response and reuses it when
    offline, rather than the frontend carrying its own copy of the templates —
    a second copy in the repo is exactly the drift this endpoint exists to
    prevent.
    """
    return {
        "templates": {
            "briefing": P.BRIEFING,
            "essence": P.ESSENCE,
            "recap": P.RECAP,
            "narrative": P.NARRATIVE,
            "minutes": P.MINUTES,
        },
        "speaker_note": P.SPEAKER_NOTE,
        # Appended after the transcript by build_summary_prompt. Restated there
        # because the instruction at the top of a long template drifts.
        "language_footer": (
            "\n\n---\n\nWrite the entire summary in {target_language}, "
            "regardless of the language of the transcript. Quotations may stay "
            "in their original language."
        ),
        "context_wrapper": (
            "\n<user_provided_context>\n"
            "Critical context from the user \u2014 use as source of truth for "
            "names, projects, and technical terms.\n---\n{context}\n---\n"
            "</user_provided_context>\n"
        ),
    }


@router.get("/api/meetings/{mid}/summary-prompt", response_model=SummaryPromptOut)
def get_summary_prompt(mid: uuid.UUID, access: Workspace, summary_length: str | None = None):
    """
    The exact prompt this meeting's summary was (or would be) generated from.

    Built by `tasks.build_summary_prompt`, the same function the server model path
    uses, rather than a copy in the frontend: a local model given a
    hand-rolled prompt would be measuring the prompt, not the model.
    `summary_length` overrides the meeting's stored mode, so one transcript
    can be tried in briefing and narrative form without a regenerate.
    """
    with Session(get_engine()) as db:
        meeting = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not meeting:
            raise HTTPException(status_code=404, detail="Meeting not found")

        transcript = meeting.transcript_text or _build_live_transcript(db, mid)
        if tasks.transcript_too_brief(transcript):
            raise HTTPException(status_code=409, detail=tasks.TOO_BRIEF)

        # `is_valid_summary_length(None)` is True (it guards optional payload
        # fields elsewhere), so test for a value explicitly or an absent
        # query param would override the meeting's own mode with None.
        length = (
            summary_length
            if summary_length and is_valid_summary_length(summary_length)
            else meeting.summary_length
        )
        prompt, target_language, mode = tasks.build_summary_prompt(
            transcript,
            length,
            meeting.summary_language_mode,
            meeting.summary_custom_language,
            meeting.context,
            meeting.started_at.strftime("%Y-%m-%d") if meeting.started_at else None,
            meeting.duration_seconds,
        )
    return SummaryPromptOut(
        prompt=prompt,
        target_language=target_language,
        summary_length=mode,
        prompt_chars=len(prompt),
    )


@router.post("/api/meetings/{mid}/publish", response_model=PublishStatus)
def publish_meeting(
    mid: uuid.UUID,
    body: PublishPayload,
    request: Request,
    access: Editor,
    existing_only: bool = False,
):
    """Save the browser's meeting in the current workspace."""
    with write_session(get_engine()) as db:
        stone = db.get(MeetingTombstone, mid)
        mtg = db.get(Meeting, mid)
        if ((stone and stone.team_id != access.team_id)
                or (mtg and mtg.team_id != access.team_id)):
            raise HTTPException(404, "Meeting not found")
        if existing_only and mtg is None:
            _gone(db, mid, access.team_id)
        if stone:
            db.delete(stone)
        if mtg:
            if mtg.origin != "published":
                raise HTTPException(409, "This ID belongs to a recorded meeting.")
            if not existing_only:
                mtg.expires_at = None
            # The browser is the authority, so its copy wins wholesale rather
            # than field by field: `transcript` is required on the payload, so
            # a request that got this far carries the whole record.
            mtg.title = body.title
            mtg.transcript_text = body.transcript
            mtg.summary_markdown = body.summary_markdown
            mtg.context = body.context
            mtg.summary_length = body.summary_length or mtg.summary_length
            mtg.summary_language_mode = (
                body.summary_language_mode or mtg.summary_language_mode
            )
            mtg.summary_custom_language = body.summary_custom_language
            mtg.timezone = body.timezone or mtg.timezone
            mtg.duration_seconds = body.duration_seconds
            mtg.word_count = body.word_count
            mtg.speaker_count = body.speaker_count
        else:
            mtg = Meeting(
                id=mid,
                team_id=access.team_id,
                title=body.title,
                started_at=body.started_at or dt.datetime.utcnow(),
                transcript_text=body.transcript,
                summary_markdown=body.summary_markdown,
                context=body.context,
                summary_length=body.summary_length or "narrative",
                summary_language_mode=body.summary_language_mode or "auto",
                summary_custom_language=body.summary_custom_language,
                timezone=body.timezone,
                duration_seconds=body.duration_seconds,
                word_count=body.word_count,
                speaker_count=body.speaker_count,
                # It came in labelled or it did not; either way the pipeline
                # has nothing left to add without the audio.
                diarization_attempted=True,
                origin="published",
                expires_at=None,
                owner_hash=_hash_token(body.owner_token),
                user_agent=_os_family(request.headers.get("user-agent")),
                # Finished on arrival: never queue a summary for one of these.
                done=True,
                final_received=True,
                expected_chunks=0,
                received_chunks=0,
                summary_task_queued=True,
            )
            db.add(mtg)

        return PublishStatus(
            id=mid, published=True, expires_at=mtg.expires_at, origin=mtg.origin
        )


@router.delete("/api/meetings/{mid}/publish", response_model=PublishStatus)
def unpublish_meeting(mid: uuid.UUID, access: Editor):
    """
    Delete a browser-originated workspace copy and its associated links.
    """
    with write_session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            _gone(db, mid, access.team_id)

        if mtg.origin != "published":
            raise HTTPException(409, "Use share management to revoke links to recordings.")
        _entomb(db, mtg, "deleted")
        return PublishStatus(
            id=mid, published=False, expires_at=None, origin="published"
        )


@router.get("/api/meetings/{mid}/export", response_model=MeetingExport)
def export_meeting(mid: uuid.UUID, access: Workspace):
    """
    Everything needed to rebuild this meeting inside a browser.

    Reading is deliberately open, exactly as the summary page is: anyone who
    can read a meeting can already see all of this. It is `Make private` that
    is gated, because that destroys the server's copy.
    """
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            _gone(db, mid, access.team_id)
        if not mtg.done:
            raise HTTPException(409, "This meeting is still being processed.")
        return MeetingExport(
            id=mtg.id,
            title=mtg.title,
            started_at=mtg.started_at,
            transcript=mtg.transcript_text or _build_live_transcript(db, mid),
            summary_markdown=mtg.summary_markdown,
            context=mtg.context,
            summary_length=mtg.summary_length,
            summary_language_mode=mtg.summary_language_mode,
            summary_custom_language=mtg.summary_custom_language,
            timezone=mtg.timezone,
            duration_seconds=mtg.duration_seconds,
            word_count=mtg.word_count,
            speaker_count=mtg.speaker_count,
            client_stats=mtg.client_stats,
            expires_at=mtg.expires_at,
            origin=mtg.origin,
        )


@router.post("/api/meetings/{mid}/make-private", status_code=200)
def make_meeting_private(mid: uuid.UUID, access: Editor):
    """
    Remove a meeting from the server because the browser now holds it.

    Called only after the client has written and verified its own copy — this
    is destructive and there is nothing to undo it with. The tombstone is why
    anyone else's next visit is an explanation rather than a 404.
    """
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            _gone(db, mid, access.team_id)

        if not mtg.done:
            raise HTTPException(409, "Wait until the summary is finished.")
        _entomb(db, mtg, "made_private")
    return {"ok": True}


@router.put("/api/meetings/{mid}/chunks/{chunk_index}/transcript", status_code=200)
def update_chunk_transcript(
    mid: uuid.UUID, chunk_index: int, payload: ChunkTranscriptUpdate, access: Editor
):
    """Store the text (and word timings) the browser produced for one chunk."""
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(404, "Meeting not found")
        if not mtg.client_processing:
            raise HTTPException(409, "Meeting is not in on-device mode")

        mc = db.exec(
            select(MeetingChunk).where(
                MeetingChunk.meeting_id == mid, MeetingChunk.chunk_index == chunk_index
            )
        ).first()
        if not mc:
            # Text can arrive before the audio upload; the path is filled in
            # by /api/chunks when it lands.
            mc = MeetingChunk(meeting_id=mid, chunk_index=chunk_index, path="")
        mc.text = payload.text.strip()
        mc.segments_json = (
            json.dumps([s.model_dump() for s in payload.segments])
            if payload.segments
            else None
        )
        mc.audio_seconds = payload.audio_seconds
        mtg.last_activity = dt.datetime.utcnow()
        db.add(mc)
        db.add(mtg)
        db.commit()
    return {"ok": True}


@router.post("/api/meetings/{mid}/finalize", status_code=202)
def finalize_client_meeting(mid: uuid.UUID, payload: ClientFinalizePayload, access: Editor):
    """The browser is done: take its labelled transcript and summarize it."""
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(404, "Meeting not found")
        if not mtg.client_processing:
            raise HTTPException(409, "Meeting is not in on-device mode")
        if mtg.done:
            return {"ok": True, "already_done": True}

        mtg.transcript_text = payload.transcript.strip()
        mtg.speaker_count = payload.speaker_count
        mtg.duration_seconds = payload.duration_seconds
        mtg.client_stats = (
            json.dumps(payload.client_stats) if payload.client_stats else None
        )
        mtg.diarization_attempted = payload.speaker_count is not None
        mtg.final_received = True
        if mtg.expected_chunks is None:
            mtg.expected_chunks = mtg.received_chunks
        mtg.last_activity = dt.datetime.utcnow()

        queue = not mtg.summary_task_queued
        mtg.summary_task_queued = True
        db.add(mtg)
        db.commit()

    if queue:
        get_executor().submit(tasks.generate_summary_only, str(mid))
    LOGGER.info(
        "⚡ Meeting %s: on-device transcript received (%d chars). Summarizing.",
        mid,
        len(payload.transcript),
    )
    return {"ok": True}


@router.post("/api/meetings/{mid}/client-fallback", status_code=202)
def client_fallback(mid: uuid.UUID, access: Editor):
    """
    The browser gave up (model failed to load, tab ran out of memory, …).
    Hand the meeting back to the normal server pipeline: transcribe every
    chunk that has no text yet, then diarize and summarize as usual.
    """
    with Session(get_engine()) as db:
        mtg = db.exec(select(Meeting).where(Meeting.id == mid, Meeting.team_id == access.team_id)).first()
        if not mtg:
            raise HTTPException(404, "Meeting not found")
        if not mtg.client_processing:
            return {"ok": True, "requeued": 0}
        mtg.client_processing = False
        mtg.last_activity = dt.datetime.utcnow()
        db.add(mtg)
        db.commit()

        pending = db.exec(
            select(MeetingChunk.chunk_index, MeetingChunk.path)
            .where(MeetingChunk.meeting_id == mid)
            .where(MeetingChunk.text.is_(None))
            .where(MeetingChunk.path != "")
        ).all()

    for chunk_index, path in pending:
        get_executor().submit(
            tasks.process_transcription_and_summary, str(mid), chunk_index, path
        )
    LOGGER.warning(
        "⚡ Meeting %s: browser fell back to server processing (%d chunk(s) re-queued).",
        mid,
        len(pending),
    )
    return {"ok": True, "requeued": len(pending)}


@router.get("/api/models")
def list_model_files():
    """
    What the browser needs to diarize on-device: the two ONNX models the
    server already caches (served below — GitHub releases send no CORS
    headers) and the tunables from .env, so both sides agree.
    """
    seg, emb = diarization.model_paths()
    if not seg.exists() or not emb.exists():
        raise HTTPException(
            404,
            "Diarization models are not downloaded on the server (utils/fetch_diarization_models.py).",
        )
    return {
        "segmentation": {
            "url": "/api/models/segmentation",
            "name": seg.name,
            "bytes": seg.stat().st_size,
        },
        "embedding": {
            "url": "/api/models/embedding",
            "name": emb.name,
            "bytes": emb.stat().st_size,
        },
        "config": {
            "window_shift_ratio": settings.diarization_window_shift_ratio,
            "cluster_threshold": settings.diarization_cluster_threshold,
            "min_speaker_share": settings.diarization_min_speaker_share,
            "min_duration_on": settings.diarization_min_duration_on,
            "min_duration_off": settings.diarization_min_duration_off,
        },
    }


@router.get("/api/models/{name}")
def get_model_file(name: str):
    seg, emb = diarization.model_paths()
    path = {"segmentation": seg, "embedding": emb}.get(name)
    if path is None:
        raise HTTPException(404, "Unknown model")
    if not path.exists():
        raise HTTPException(404, "Model not downloaded on the server")
    return FileResponse(
        path,
        media_type="application/octet-stream",
        filename=path.name,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
