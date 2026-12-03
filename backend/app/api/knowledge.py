import json
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlmodel import Session

from ..db.session import get_engine
from ..services.accounts import check_membership, current_user
from ..services.knowledge_index import index_status, sync_workspace
from ..services.knowledge_search import REFUSAL, active_chunks, answer, search
from .access import Editor, Workspace

router = APIRouter(prefix="/api/v1/kb", tags=["workspace knowledge"])


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=500)


def _event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/status")
def status(access: Workspace):
    return index_status(access.team_id)


@router.post("/sync", status_code=202)
def sync(background: BackgroundTasks, access: Editor):
    background.add_task(sync_workspace, access.team_id)
    return {"accepted": True}


def _authorized(request: Request, team_id: UUID, user_id: UUID) -> bool:
    with Session(get_engine()) as db:
        try:
            actor = current_user(request, db)
            if actor != user_id:
                return False
            check_membership(db, actor, team_id)
            return True
        except HTTPException:
            return False


@router.post("/query")
def query(body: Question, request: Request, access: Workspace):
    question = body.question.strip()
    if len(question) < 2:
        raise HTTPException(422, "Enter a question with at least two characters.")

    def stream():
        candidates = search(access.team_id, question)
        if not _authorized(request, access.team_id, access.user_id):
            yield _event("error", {"message": "Workspace access has ended."})
            return
        valid = active_chunks(access.team_id, {row.chunk.id for row in candidates})
        candidates = [row for row in candidates if row.chunk.id in valid]
        yield _event("sources", {"items": [row.citation() for row in candidates]})
        mode, claims = answer(access.team_id, question, candidates)
        if not _authorized(request, access.team_id, access.user_id):
            yield _event("error", {"message": "Workspace access has ended."})
            return
        present = active_chunks(
            access.team_id, {claim["citation"]["id"] for claim in claims}
        )
        verified = [claim for claim in claims if claim["citation"]["id"] in present]
        for claim in verified:
            yield _event("claim", claim)
        if not verified:
            yield _event("refusal", {"message": REFUSAL})
        yield _event("done", {"mode": mode, "answered": bool(verified)})

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
