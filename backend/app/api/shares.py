from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlmodel import Session, select

from ..db.jobs import Job, JobStatus, TranscriptSegment
from ..db.session import get_engine, read_snapshot, write_session
from ..db.teams import ShareLink
from ..db.tenant import now_ms
from ..models import Meeting
from ..services.accounts import audit, check_membership, token_hash
from .access import EDITORS, Editor

router = APIRouter(prefix="/api/v1", tags=["read-only sharing"])


class ShareCreate(BaseModel):
    job_id: UUID | None = None
    meeting_id: UUID | None = None
    expires_in_hours: int = Field(default=24, ge=1, le=24 * 30)


class ShareToken(BaseModel):
    token: str = Field(min_length=43, max_length=43)


def _share_view(link: ShareLink) -> dict:
    return link.model_dump(exclude={"token_hash"}, mode="json")


@router.post("/shares", status_code=201)
def create_share(body: ShareCreate, request: Request, access: Editor):
    if (body.job_id is None) == (body.meeting_id is None):
        raise HTTPException(422, "Choose one job or meeting to share.")
    with write_session(get_engine()) as db:
        check_membership(db, access.user_id, access.team_id, EDITORS)
        if body.job_id is not None:
            job = db.exec(
                select(Job).where(Job.id == body.job_id, Job.team_id == access.team_id)
            ).first()
            if job is None:
                raise HTTPException(404, "Job not found.")
            if job.parent_job_id is not None:
                raise HTTPException(422, "Choose a source media job to share.")
            if job.status != JobStatus.DONE:
                raise HTTPException(409, "Wait until the job finishes before sharing.")
        else:
            meeting = db.exec(
                select(Meeting).where(
                    Meeting.id == body.meeting_id, Meeting.team_id == access.team_id
                )
            ).first()
            if meeting is None:
                raise HTTPException(404, "Meeting not found.")
            if not meeting.done:
                raise HTTPException(
                    409, "Wait until the meeting finishes before sharing."
                )
        token = token_urlsafe(32)
        share = ShareLink(
            team_id=access.team_id,
            created_by=access.user_id,
            token_hash=token_hash(token),
            job_id=body.job_id,
            meeting_id=body.meeting_id,
            expires_at=now_ms() + body.expires_in_hours * 3600_000,
        )
        db.add(share)
        audit(
            db,
            request,
            access.user_id,
            "share.create",
            team_id=access.team_id,
            target=str(share.id),
        )
        return {**_share_view(share), "token": token}


@router.get("/shares")
def list_shares(
    access: Editor,
    job_id: UUID | None = None,
    meeting_id: UUID | None = None,
    limit: int = Query(50, ge=1, le=100),
):
    with Session(get_engine()) as db:
        statement = select(ShareLink).where(ShareLink.team_id == access.team_id)
        if job_id is not None:
            statement = statement.where(ShareLink.job_id == job_id)
        if meeting_id is not None:
            statement = statement.where(ShareLink.meeting_id == meeting_id)
        return {
            "items": [
                _share_view(row)
                for row in db.exec(
                    statement.order_by(ShareLink.created_at.desc(), ShareLink.id).limit(
                        limit
                    )
                )
            ]
        }


@router.delete("/shares/{share_id}", status_code=204)
def revoke_share(share_id: UUID, request: Request, access: Editor):
    with write_session(get_engine()) as db:
        check_membership(db, access.user_id, access.team_id, EDITORS)
        share = db.exec(
            select(ShareLink).where(
                ShareLink.id == share_id, ShareLink.team_id == access.team_id
            )
        ).first()
        if share is None:
            raise HTTPException(404, "Share not found.")
        if share.revoked_at is None:
            share.revoked_at = now_ms()
            audit(
                db,
                request,
                access.user_id,
                "share.revoke",
                team_id=access.team_id,
                target=str(share_id),
            )


@router.post("/shares/resolve")
def read_shared_content(body: ShareToken, offset: int = Query(0, ge=0)):
    # Keep the link status and content in the same snapshot.
    with read_snapshot(get_engine()) as db:
        share = db.exec(
            select(ShareLink).where(
                ShareLink.token_hash == token_hash(body.token),
                ShareLink.revoked_at.is_(None),
                ShareLink.expires_at > now_ms(),
            )
        ).first()
        unavailable = HTTPException(404, "This share is unavailable or has expired.")
        if share is None:
            raise unavailable
        if share.meeting_id:
            meeting = db.exec(
                select(Meeting).where(
                    Meeting.id == share.meeting_id,
                    Meeting.team_id == share.team_id,
                    Meeting.done.is_(True),
                )
            ).first()
            if meeting is None:
                raise unavailable
            return {
                "title": meeting.title,
                "summary": meeting.summary_markdown,
                "transcript": meeting.transcript_text,
                "segments": [],
                "next_offset": None,
                "expires_at": share.expires_at,
            }
        job = db.exec(
            select(Job).where(
                Job.id == share.job_id,
                Job.team_id == share.team_id,
                Job.status == JobStatus.DONE,
            )
        ).first()
        if job is None:
            raise unavailable
        rows = db.exec(
            select(
                TranscriptSegment.start_ms,
                TranscriptSegment.end_ms,
                TranscriptSegment.text,
            )
            .where(TranscriptSegment.job_id == job.id)
            .order_by(TranscriptSegment.position)
            .offset(offset)
            .limit(251)
        ).all()
        return {
            "title": job.title or "Media transcript",
            "summary": job.summary_markdown,
            "transcript": None,
            "segments": [
                {"start_ms": start, "end_ms": end, "text": text}
                for start, end, text in rows[:250]
            ],
            "next_offset": offset + 250 if len(rows) > 250 else None,
            "expires_at": share.expires_at,
        }
