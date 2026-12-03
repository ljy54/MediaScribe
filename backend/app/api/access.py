from typing import Annotated
from uuid import UUID

from fastapi import Depends, HTTPException, Request
from sqlmodel import Session, select

from ..db.jobs import Glossary, Job, MediaAsset
from ..db.session import get_engine
from ..db.teams import Role
from ..services.accounts import TeamAccess, check_membership, current_user, team_list

READ_METHODS = {"GET", "HEAD", "OPTIONS"}

MANAGERS = {Role.OWNER, Role.ADMIN}
EDITORS = {*MANAGERS, Role.EDITOR}


def authenticated_user(request: Request) -> UUID:
    with Session(get_engine()) as db:
        user_id = current_user(request, db)
    expected = request.headers.get("x-expected-account-id")
    if expected is not None and expected != str(user_id):
        raise HTTPException(409, "The signed-in account changed. Reload and try again.")
    return user_id


UserId = Annotated[UUID, Depends(authenticated_user)]


def workspace(request: Request, user_id: UserId) -> TeamAccess:
    raw = request.headers.get("x-team-id") or request.query_params.get("team_id")
    with Session(get_engine()) as db:
        if raw:
            try:
                team_id = UUID(raw)
            except ValueError:
                raise HTTPException(422, "Invalid workspace ID.") from None
        else:
            teams = team_list(db, user_id)
            if not teams:
                raise HTTPException(404, "Workspace not found.")
            team_id = teams[0]["id"]
        access = check_membership(db, user_id, team_id)
    request.state.workspace = access
    return access


Workspace = Annotated[TeamAccess, Depends(workspace)]


def editor(access: Workspace) -> TeamAccess:
    if access.role not in EDITORS:
        raise HTTPException(403, "Editing requires the Editor role or higher.")
    return access


Editor = Annotated[TeamAccess, Depends(editor)]


def _require_scoped(model, resource_id: UUID, access: TeamAccess) -> None:
    with Session(get_engine()) as db:
        exists = db.exec(
            select(model.id).where(
                model.id == resource_id, model.team_id == access.team_id
            )
        ).first()
    if exists is None:
        raise HTTPException(404, "Resource not found in this workspace.")


def job_view(job_id: UUID, access: Workspace) -> TeamAccess:
    with Session(get_engine()) as db:
        job = db.exec(
            select(Job).where(Job.id == job_id, Job.team_id == access.team_id)
        ).first()
        if job is None:
            raise HTTPException(404, "Resource not found in this workspace.")
        if job.parent_job_id is not None:
            parent = db.exec(
                select(Job.id).where(
                    Job.id == job.parent_job_id, Job.team_id == access.team_id
                )
            ).first()
            if parent is None:
                raise HTTPException(404, "Resource not found in this workspace.")
    return access


def job_edit(job_id: UUID, access: Editor) -> TeamAccess:
    return job_view(job_id, access)


def asset_view(asset_id: UUID, access: Workspace) -> TeamAccess:
    _require_scoped(MediaAsset, asset_id, access)
    return access


def glossary_view(glossary_id: UUID, access: Workspace) -> TeamAccess:
    _require_scoped(Glossary, glossary_id, access)
    return access


def glossary_edit(glossary_id: UUID, access: Editor) -> TeamAccess:
    return glossary_view(glossary_id, access)


JobViewer = Annotated[TeamAccess, Depends(job_view)]
JobEditor = Annotated[TeamAccess, Depends(job_edit)]
AssetViewer = Annotated[TeamAccess, Depends(asset_view)]
GlossaryViewer = Annotated[TeamAccess, Depends(glossary_view)]
GlossaryEditor = Annotated[TeamAccess, Depends(glossary_edit)]
