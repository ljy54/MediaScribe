from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from ..db.knowledge import ActionStatus
from ..services import action_agent as agent
from ..services.knowledge_index import SourceRef
from .access import Editor, Workspace

router = APIRouter(prefix="/api/v1", tags=["action item agent"])


class SourceSelection(BaseModel):
    job_id: UUID | None = None
    meeting_id: UUID | None = None

    def source(self) -> SourceRef | None:
        if self.job_id and self.meeting_id:
            raise HTTPException(422, "Choose one source.")
        if self.job_id:
            return SourceRef("job", self.job_id)
        if self.meeting_id:
            return SourceRef("meeting", self.meeting_id)
        return None


class CreateProposal(agent.ActionDraft, SourceSelection):
    pass


class ExtractProposal(SourceSelection):
    focus: str | None = Field(default=None, max_length=240)


class StatusProposal(BaseModel):
    item_id: UUID
    version: int = Field(ge=1)
    status: ActionStatus


@router.get("/action-items")
def action_items(
    access: Workspace,
    offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    status: ActionStatus | None = None,
):
    return {"items": agent.list_actions(access.team_id, offset, limit, status)}


@router.get("/action-proposals")
def list_proposals(access: Editor):
    return {"items": agent.list_proposals(access)}


@router.post("/action-proposals/create", status_code=201)
def propose_create(body: CreateProposal, request: Request, access: Editor):
    return agent.propose_create(request, access, body, body.source())


@router.post("/action-proposals/extract")
def propose_extraction(body: ExtractProposal, request: Request, access: Editor):
    return {
        "proposal": agent.extract_proposal(
            request,
            access,
            (body.focus or "").strip() or agent.DEFAULT_EXTRACTION,
            body.source(),
        )
    }


@router.post("/action-proposals/status", status_code=201)
def propose_status(body: StatusProposal, request: Request, access: Editor):
    return agent.propose_status(
        request, access, body.item_id, body.version, body.status
    )


@router.post("/action-proposals/{proposal_id}/confirm")
def confirm(proposal_id: UUID, request: Request, access: Editor):
    return agent.confirm(request, access, proposal_id)


@router.post("/action-proposals/{proposal_id}/dismiss")
def dismiss(proposal_id: UUID, request: Request, access: Editor):
    return agent.dismiss(request, access, proposal_id)


@router.post("/action-proposals/{proposal_id}/undo")
def undo(proposal_id: UUID, request: Request, access: Editor):
    return agent.undo(request, access, proposal_id)
