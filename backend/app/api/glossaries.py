from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, Query, Response, UploadFile
from pydantic import BaseModel, Field
from .access import Editor, GlossaryEditor, GlossaryViewer, Workspace
from .workspace_route import WorkspaceRoute

from ..services.dashboard import workspace_summary
from ..services import glossaries as glossary_service

router = APIRouter(prefix="/api/v1", tags=["glossaries and translations"], route_class=WorkspaceRoute)


class GlossaryCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    source_lang: str = Field(default="auto", max_length=16)
    target_lang: str = Field(min_length=2, max_length=16)
    description: str | None = Field(default=None, max_length=500)


class GlossaryPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    source_lang: str | None = Field(default=None, max_length=16)
    target_lang: str | None = Field(default=None, min_length=2, max_length=16)
    description: str | None = Field(default=None, max_length=500)


class GlossaryTermUpsert(BaseModel):
    source_term: str = Field(min_length=1, max_length=200)
    target_term: str = Field(min_length=1, max_length=200)
    priority: int = Field(default=100, ge=0, le=10000)
    case_sensitive: bool = False
    notes: str | None = Field(default=None, max_length=300)


class GlossaryTermPatch(BaseModel):
    source_term: str | None = Field(default=None, min_length=1, max_length=200)
    target_term: str | None = Field(default=None, min_length=1, max_length=200)
    priority: int | None = Field(default=None, ge=0, le=10000)
    case_sensitive: bool | None = None
    notes: str | None = Field(default=None, max_length=300)


@router.get("/glossaries")
def list_glossaries(access: Workspace):
    return {"items": glossary_service.list_glossaries(access.team_id)}


@router.post("/glossaries", status_code=201)
def create_glossary(payload: GlossaryCreate, access: Editor):
    return glossary_service.create_glossary(
        name=payload.name,
        source_lang=payload.source_lang,
        target_lang=payload.target_lang,
        description=payload.description,
        team_id=access.team_id,
    )


@router.get("/glossaries/{glossary_id}")
def get_glossary(glossary_id: UUID, _access: GlossaryViewer):
    return glossary_service.get_glossary(glossary_id)


@router.patch("/glossaries/{glossary_id}")
def update_glossary(glossary_id: UUID, _access: GlossaryEditor, payload: GlossaryPatch):
    return glossary_service.update_glossary(
        glossary_id,
        name=payload.name,
        source_lang=payload.source_lang,
        target_lang=payload.target_lang,
        description=payload.description,
    )


@router.delete("/glossaries/{glossary_id}", status_code=204)
def delete_glossary(glossary_id: UUID, _access: GlossaryEditor):
    glossary_service.delete_glossary(glossary_id)
    return Response(status_code=204)


@router.post("/glossaries/{glossary_id}/terms", status_code=201)
def upsert_glossary_term(glossary_id: UUID, _access: GlossaryEditor, payload: GlossaryTermUpsert):
    return glossary_service.add_or_upsert_term(
        glossary_id,
        source_term=payload.source_term,
        target_term=payload.target_term,
        priority=payload.priority,
        case_sensitive=payload.case_sensitive,
        notes=payload.notes,
    )


@router.patch("/glossaries/{glossary_id}/terms/{term_id}")
def update_glossary_term(
    glossary_id: UUID, _access: GlossaryEditor, term_id: int, payload: GlossaryTermPatch
):
    return glossary_service.update_term(
        glossary_id,
        term_id,
        source_term=payload.source_term,
        target_term=payload.target_term,
        priority=payload.priority,
        case_sensitive=payload.case_sensitive,
        notes=payload.notes,
    )


@router.delete("/glossaries/{glossary_id}/terms/{term_id}")
def delete_glossary_term(glossary_id: UUID, _access: GlossaryEditor, term_id: int):
    return glossary_service.delete_term(glossary_id, term_id)


@router.post("/glossaries/{glossary_id}/terms/import")
def import_glossary_terms(
    glossary_id: UUID, _access: GlossaryEditor, file: Annotated[UploadFile, File()]
):
    data = file.file.read()
    return glossary_service.import_terms_file(glossary_id, file.filename, data)


@router.get("/glossaries/{glossary_id}/terms/export")
def export_glossary_terms(
    glossary_id: UUID, _access: GlossaryViewer, fmt: str = Query("csv", pattern=r"^(csv|xlsx)$")
):
    data, media_type, filename = glossary_service.export_terms_file(glossary_id, fmt)
    return Response(
        content=data,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/dashboard/summary")
def dashboard_summary(access: Workspace):
    return workspace_summary(access.team_id)
