import asyncio
import json
import mimetypes
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import quote
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
)
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator
from sqlmodel import Session
from starlette.concurrency import run_in_threadpool

from ..db.jobs import TERMINAL, JobStatus, JobType, MediaAsset
from ..db.session import get_engine, read_snapshot, write_session
from ..services import exports as export_service
from ..services import jobs, subtitle_quality
from ..services import segments as segment_service
from ..services import terminology as terminology_service
from ..services import translations as translation_service
from ..services import video_exports as video_service
from ..services.accounts import check_membership, current_user
from ..services.job_state import JobError
from .access import AssetViewer, Editor, JobEditor, JobViewer, Workspace
from .media_response import media_response
from .workspace_route import WorkspaceRoute

router = APIRouter(prefix="/api/v1", tags=["media jobs"], route_class=WorkspaceRoute)


class JobCreate(BaseModel):
    asset_id: UUID
    type: JobType = JobType.TRANSCRIBE
    language: str | None = Field(default=None, pattern=r"^[a-zA-Z]{2,3}$")
    target_langs: list[str] = Field(default_factory=list)
    glossary_id: UUID | None = None
    terminology_review: bool = False

    @field_validator("language")
    @classmethod
    def normalize_language(cls, value: str | None) -> str | None:
        return value.lower() if value else None

    @field_validator("target_langs")
    @classmethod
    def normalize_target_langs(cls, value: list[str]) -> list[str]:
        return [item.strip().lower() for item in value if item.strip()]

    @field_validator("type")
    @classmethod
    def source_type_only(cls, value: JobType) -> JobType:
        if value in (JobType.TRANSLATE, JobType.RENDER):
            raise ValueError("Use the corresponding operation endpoint for derived jobs.")
        return value


class SegmentPatch(BaseModel):
    text: str | None = Field(default=None, max_length=2000)
    start_ms: int | None = Field(default=None, ge=0)
    end_ms: int | None = Field(default=None, gt=0)
    speaker_label: str | None = Field(default=None, max_length=80)
    clear_speaker: bool = False


class SegmentSplit(BaseModel):
    split_ms: int | None = Field(default=None, gt=0)
    char_offset: int | None = Field(default=None, gt=0)


class SegmentMerge(BaseModel):
    segment_ids: list[int] = Field(min_length=2)


class SpeakerRename(BaseModel):
    label: str = Field(min_length=1, max_length=80)


class RevisionCreate(BaseModel):
    note: str | None = Field(default=None, max_length=200)


class ExportCreate(BaseModel):
    format: str = Field(pattern=r"^(srt|vtt|ass|txt|json|md)$")
    include_speakers: bool = False
    font_size: int | None = Field(default=None, ge=12, le=120)
    lang: str | None = Field(default=None, max_length=16)
    bilingual: bool = False
    subtitle_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class JobTranslateRequest(BaseModel):
    target_lang: str = Field(min_length=2, max_length=16)
    glossary_id: UUID | None = None
    force: bool = False


class ExpectedSegmentVersion(BaseModel):
    segment_id: int
    source_version: int | None = None
    translation_version: int | None = None


class TranslationOperationCreate(BaseModel):
    target_lang: str = Field(min_length=2, max_length=16)
    segment_ids: list[int] | None = None
    glossary_id: UUID | None = None
    expected_version: int | None = Field(default=None, ge=0)
    expected_segment_versions: list[ExpectedSegmentVersion] | None = None
    force: bool = False
    only_outdated: bool = False


class TranslationPatch(BaseModel):
    translated_text: str = Field(min_length=1, max_length=2000)
    expected_version: int | None = Field(default=None, ge=1)


class TerminologyCandidatePatch(BaseModel):
    id: str | None = None
    source_term: str = Field(default="", max_length=120)
    target_term: str = Field(default="", max_length=200)
    target_lang: str | None = Field(default=None, max_length=16)
    case_sensitive: bool = False
    priority: int = Field(default=90, ge=1, le=99)
    notes: str | None = Field(default=None, max_length=400)
    status: str = Field(default="APPROVED", max_length=20)
    conflict: dict | None = None
    source_excerpt: str | None = Field(default=None, max_length=400)


class TerminologyDraftPatch(BaseModel):
    expected_version: int = Field(ge=0)
    topic_summary: str | None = Field(default=None, max_length=1200)
    candidates: list[TerminologyCandidatePatch] | None = None


class TerminologyExtractRequest(BaseModel):
    target_langs: list[str] | None = None


class TerminologyConfirmRequest(BaseModel):
    expected_version: int = Field(ge=0)
    topic_summary: str | None = Field(default=None, max_length=1200)
    candidates: list[TerminologyCandidatePatch] | None = None
    retranslate: bool = True


LanguageCode = Annotated[str, Field(pattern=r"^[a-zA-Z]{2,3}(?:-[a-zA-Z0-9]{2,8})?$")]


class CueSelection(BaseModel):
    lang: LanguageCode
    include_speakers: bool = False
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    cue_id: str = Field(pattern=r"^[a-f0-9]{64}$")


class CueReviewCreate(CueSelection):
    reason: str = Field(min_length=1, max_length=500)


class VideoExportCreate(BaseModel):
    lang: LanguageCode
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    include_speakers: bool = False
    mode: Literal["subtitles", "dub"] = "subtitles"
    voice: str | None = Field(default=None, max_length=60)
    rate: int = Field(default=0, ge=-20, le=35)
    mix: Literal["replace", "duck"] = "replace"


class DubClipCreate(BaseModel):
    lang: LanguageCode
    version: str = Field(pattern=r"^[a-f0-9]{64}$")
    include_speakers: bool = False
    cue_id: str = Field(pattern=r"^[a-f0-9]{64}$")
    voice: str = Field(min_length=1, max_length=60)
    rate: int = Field(default=0, ge=-20, le=35)
    regenerate: bool = False


CONFLICT_ERROR_CODES = {
    "ERR_JOB_STATE",
    "ERR_SEGMENT_OVERLAP",
    "ERR_VERSION_CONFLICT",
    "ERR_TRANSLATION_CONFLICT",
    "ERR_TRANSLATION_INCOMPLETE",
    "ERR_TRANSLATE_UP_TO_DATE",
    "ERR_TERMINOLOGY_CONFLICT",
    "ERR_SUBTITLE_QUALITY",
}


def job_error_response(_: Request, error: JobError) -> JSONResponse:
    if error.code.endswith("_NOT_FOUND"):
        status = 404
    elif error.code == "ERR_MEDIA_TOO_LARGE":
        status = 413
    elif error.code in CONFLICT_ERROR_CODES:
        status = 409
    else:
        status = 400
    return JSONResponse({"code": error.code, "detail": str(error)}, status_code=status)


@router.post("/assets", status_code=201)
def upload_asset(access: Editor, file: Annotated[UploadFile, File()]):
    asset = jobs.upload_asset(file.file, file.filename, team_id=access.team_id)
    return asset.model_dump(exclude={"storage_path"}, mode="json")


@router.get("/assets/{asset_id}")
def asset_detail(asset_id: UUID, _access: AssetViewer):
    return jobs.get_asset(asset_id)


@router.get("/assets/{asset_id}/media")
def asset_media(asset_id: UUID, _access: AssetViewer, request: Request):
    with Session(get_engine()) as session:
        asset = session.get(MediaAsset, asset_id)
        if asset is None:
            raise JobError("ERR_ASSET_NOT_FOUND", "Media asset not found.")
        path = Path(asset.storage_path)
        if not path.is_file():
            raise JobError("ERR_ASSET_NOT_FOUND", "Media file is not available.")
        media_type, _ = mimetypes.guess_type(asset.filename)
        return media_response(
            path, asset.filename, media_type or "application/octet-stream",
            request.headers.get("range"), request.headers.get("if-range"),
        )


@router.post("/jobs", status_code=202)
def create_job(payload: JobCreate, response: Response, access: Editor):
    result, created = jobs.submit(
        payload.asset_id,
        payload.type,
        payload.language,
        target_langs=payload.target_langs,
        glossary_id=payload.glossary_id,
        terminology_review=payload.terminology_review,
        team_id=access.team_id,
    )
    if not created:
        response.status_code = 200
    return result


@router.get("/jobs")
def list_jobs(
    access: Workspace,
    status: JobStatus | None = None,
    parent_job_id: UUID | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
):
    return {
        "items": jobs.list_jobs(
            status, offset, limit, team_id=access.team_id, parent_job_id=parent_job_id
        )
    }


@router.get("/jobs/{job_id}")
def job_detail(job_id: UUID, _access: JobViewer):
    return jobs.get_job(job_id)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: UUID, _access: JobEditor):
    return jobs.cancel(job_id)


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry_job(job_id: UUID, _access: JobEditor):
    return jobs.retry(job_id)


@router.get("/jobs/{job_id}/segments")
def transcript(
    job_id: UUID, _access: JobViewer,
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=250),
):
    return jobs.segments(job_id, offset, limit)


@router.patch("/segments/{segment_id}")
def patch_segment(segment_id: int, payload: SegmentPatch, access: Editor):
    return segment_service.update_segment(
        segment_id,
        text=payload.text,
        start_ms=payload.start_ms,
        end_ms=payload.end_ms,
        speaker_label=payload.speaker_label,
        clear_speaker=payload.clear_speaker,
        team_id=access.team_id,
    )


@router.post("/segments/{segment_id}/split")
def split_segment(segment_id: int, payload: SegmentSplit, access: Editor):
    return segment_service.split_segment(
        segment_id, split_ms=payload.split_ms, char_offset=payload.char_offset, team_id=access.team_id
    )


@router.post("/jobs/{job_id}/segments/merge")
def merge_job_segments(job_id: UUID, _access: JobEditor, payload: SegmentMerge):
    return segment_service.merge_segments(job_id, payload.segment_ids)


@router.post("/jobs/{job_id}/segments/undo")
def undo_job_segments(job_id: UUID, _access: JobEditor):
    return segment_service.undo_segments(job_id)


@router.patch("/jobs/{job_id}/speakers/{speaker_id}")
def rename_job_speaker(job_id: UUID, _access: JobEditor, speaker_id: int, payload: SpeakerRename):
    return segment_service.rename_speaker(job_id, speaker_id, payload.label)


@router.get("/jobs/{job_id}/revisions")
def list_job_revisions(job_id: UUID, _access: JobViewer):
    return {"items": segment_service.list_revisions(job_id)}


@router.post("/jobs/{job_id}/revisions", status_code=201)
def create_job_revision(job_id: UUID, _access: JobEditor, payload: RevisionCreate):
    return segment_service.save_revision(job_id, note=payload.note)


@router.post("/jobs/{job_id}/revisions/{version}/restore")
def restore_job_revision(job_id: UUID, _access: JobEditor, version: int):
    return segment_service.restore_revision(job_id, version)


@router.get("/jobs/{job_id}/terminology")
def get_job_terminology(job_id: UUID, access: JobViewer):
    return terminology_service.get_job_terminology(job_id, team_id=access.team_id)


@router.patch("/jobs/{job_id}/terminology")
def patch_job_terminology(
    job_id: UUID,
    access: JobEditor,
    payload: TerminologyDraftPatch,
    request: Request,
):
    return terminology_service.update_job_terminology(
        job_id,
        expected_version=payload.expected_version,
        topic_summary=payload.topic_summary,
        candidates=[item.model_dump() for item in payload.candidates]
        if payload.candidates is not None
        else None,
        team_id=access.team_id,
        actor_id=access.user_id,
        request=request,
    )


@router.post("/jobs/{job_id}/terminology/extract")
def extract_job_terminology(
    job_id: UUID,
    access: JobEditor,
    request: Request,
    payload: TerminologyExtractRequest | None = None,
):
    return terminology_service.extract_job_terminology(
        job_id,
        target_langs=payload.target_langs if payload else None,
        team_id=access.team_id,
        actor_id=access.user_id,
        request=request,
    )


@router.post("/jobs/{job_id}/terminology/confirm", status_code=202)
def confirm_job_terminology(
    job_id: UUID,
    access: JobEditor,
    payload: TerminologyConfirmRequest,
    request: Request,
    response: Response,
):
    result = terminology_service.confirm_job_terminology(
        job_id,
        expected_version=payload.expected_version,
        topic_summary=payload.topic_summary,
        candidates=[item.model_dump() for item in payload.candidates]
        if payload.candidates is not None
        else None,
        retranslate=payload.retranslate,
        team_id=access.team_id,
        actor_id=access.user_id,
        request=request,
    )
    if result["already_confirmed"] or not result["dispatched"]:
        response.status_code = 200
    return result


@router.post("/jobs/{job_id}/translation-operations", status_code=202)
def create_translation_operation(
    job_id: UUID,
    access: JobEditor,
    payload: TranslationOperationCreate,
    response: Response,
):
    result, created = translation_service.submit_translation_operation(
        job_id,
        target_lang=payload.target_lang,
        segment_ids=payload.segment_ids,
        glossary_id=payload.glossary_id,
        expected_version=payload.expected_version,
        expected_segment_versions=[
            item.model_dump() for item in payload.expected_segment_versions
        ]
        if payload.expected_segment_versions
        else None,
        force=payload.force,
        only_outdated=payload.only_outdated,
        team_id=access.team_id,
    )
    if not created and result["status"] == JobStatus.DONE.value:
        response.status_code = 200
    return result


@router.get("/jobs/{job_id}/translation-operations")
def list_translation_operations(
    job_id: UUID,
    access: JobViewer,
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
):
    return {
        "items": jobs.list_jobs(
            None, offset, limit, team_id=access.team_id, parent_job_id=job_id
        )
    }


@router.post("/jobs/{job_id}/translate", deprecated=True)
def translate_job_segments(
    job_id: UUID,
    _access: JobEditor,
    payload: JobTranslateRequest,
    response: Response,
):
    response.headers["Deprecation"] = "true"
    return translation_service.translate_job(
        job_id,
        target_lang=payload.target_lang,
        glossary_id=payload.glossary_id,
        force=payload.force,
    )


@router.get("/jobs/{job_id}/translations")
def list_job_translations(job_id: UUID, _access: JobViewer, target_lang: str | None = None):
    return translation_service.list_job_translations(job_id, target_lang=target_lang)


@router.patch("/translations/{translation_id}")
def patch_translation(translation_id: int, payload: TranslationPatch, access: Editor):
    return translation_service.update_translation_text(
        translation_id,
        translated_text=payload.translated_text,
        expected_version=payload.expected_version,
        team_id=access.team_id,
    )


@router.get("/jobs/{job_id}/subtitle-quality")
def get_subtitle_quality(job_id: UUID, _access: JobViewer, lang: LanguageCode, include_speakers: bool = False):
    with read_snapshot(get_engine()) as session:
        job = jobs._lookup(session, job_id)
        return {
            **subtitle_quality.build_timeline(session, job, lang, include_speakers=include_speakers),
            "voices": video_service.supported_voices(lang),
        }


@router.post("/jobs/{job_id}/subtitle-quality/reviews")
def review_subtitle_cue(job_id: UUID, access: JobEditor, payload: CueReviewCreate):
    with write_session(get_engine()) as session:
        job = jobs._lookup(session, job_id)
        return {
            **subtitle_quality.review_cue(session, job, actor_id=access.user_id, **payload.model_dump()),
            "voices": video_service.supported_voices(payload.lang),
        }


@router.post("/jobs/{job_id}/subtitle-quality/suggestions")
def suggest_shorter_subtitle(job_id: UUID, access: JobEditor, payload: CueSelection):
    return subtitle_quality.suggest_shorter(job_id, access.team_id, **payload.model_dump())


@router.post("/jobs/{job_id}/video-exports", status_code=202)
def create_video_export(job_id: UUID, access: JobEditor, payload: VideoExportCreate, response: Response):
    result, queued = video_service.submit(job_id, team_id=access.team_id, **payload.model_dump())
    if not queued:
        response.status_code = 200
    return result


@router.post("/jobs/{job_id}/dub-clips", status_code=202)
def create_dub_clip(job_id: UUID, access: JobEditor, payload: DubClipCreate, response: Response):
    result, queued = video_service.submit(
        job_id, team_id=access.team_id, mode="clip", mix="replace", **payload.model_dump()
    )
    if not queued:
        response.status_code = 200
    return result


@router.get("/jobs/{job_id}/exports")
def list_job_exports(job_id: UUID, _access: JobViewer):
    return {"items": export_service.list_exports(job_id)}


@router.post("/jobs/{job_id}/exports", status_code=201)
def create_job_export(job_id: UUID, _access: JobEditor, payload: ExportCreate):
    record, _ = export_service.create_export(
        job_id,
        payload.format,
        include_speakers=payload.include_speakers,
        font_size=payload.font_size,
        lang=payload.lang,
        bilingual=payload.bilingual,
        expected_subtitle_version=payload.subtitle_version,
    )
    return record


@router.get("/jobs/{job_id}/exports/{fmt}")
def download_job_export(
    job_id: UUID, _access: JobViewer,
    fmt: str,
    include_speakers: bool = False,
    font_size: int | None = Query(default=None, ge=12, le=120),
    lang: str | None = Query(default=None, max_length=16),
    bilingual: bool = False,
    inline: bool = False,
    subtitle_version: str | None = Query(default=None, pattern=r"^[a-f0-9]{64}$"),
):
    data, filename, mime_type = export_service.render_download(
        job_id,
        fmt,
        include_speakers=include_speakers,
        font_size=font_size,
        lang=lang,
        bilingual=bilingual,
        inline=inline,
        expected_subtitle_version=subtitle_version,
    )
    headers = {} if inline else {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return Response(data, media_type=mime_type, headers=headers)


@router.get("/exports/{export_id}/download")
def download_export_by_id(export_id: UUID, access: Workspace):
    record, path = export_service.get_export_file(export_id, team_id=access.team_id)
    return FileResponse(
        path,
        media_type=record.mime_type,
        filename=record.filename,
    )


@router.get("/jobs/{job_id}/events")
async def stream_events(
    job_id: UUID, access: JobViewer,
    request: Request,
    last_event_id: Annotated[str | None, Header()] = None,
):
    def still_authorized():
        with Session(get_engine()) as db:
            try:
                user_id = current_user(request, db)
                check_membership(db, user_id, access.team_id)
                return user_id == access.user_id
            except HTTPException:
                return False

    snapshot = await run_in_threadpool(jobs.get_job_status, job_id)
    try:
        cursor = max(0, int(last_event_id or 0))
    except ValueError:
        cursor = 0
    if cursor > snapshot["revision"]:
        cursor = 0

    async def stream():
        revision = cursor
        idle = 0
        while not await request.is_disconnected():
            if not await run_in_threadpool(still_authorized):
                return
            events = await run_in_threadpool(jobs.events_after, job_id, revision)
            for event in events:
                revision = event["revision"]
                yield f"id: {revision}\nevent: job\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            if events:
                idle = 0
            else:
                try:
                    state = await run_in_threadpool(jobs.get_job_status, job_id)
                except JobError:
                    return
                if state["revision"] == revision and state["status"] in TERMINAL:
                    return
                idle += 1
                if idle == 30:
                    yield ": heartbeat\n\n"
                    idle = 0
            if len(events) < 100:
                await asyncio.sleep(0.5)

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
