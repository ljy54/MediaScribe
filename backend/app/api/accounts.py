from secrets import token_urlsafe
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, EmailStr, Field, StringConstraints
from sqlmodel import Session, select
from typing_extensions import Annotated

from ..db.session import get_engine, write_session
from ..db.teams import AuditLog, Role, Team, TeamInvite, TeamMember, User
from ..db.tenant import now_ms
from ..services import accounts
from .access import MANAGERS, UserId

router = APIRouter(prefix="/api/v1", tags=["accounts and teams"])
Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)
]


class Login(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)


class Register(Login):
    display_name: Name
    password: str = Field(min_length=8, max_length=128)


class TeamName(BaseModel):
    name: Name


class Invite(BaseModel):
    email: EmailStr
    role: Role = Role.EDITOR
    expires_in_hours: int = Field(default=72, ge=1, le=168)


class AcceptInvite(BaseModel):
    token: str = Field(min_length=43, max_length=43)


class MemberRole(BaseModel):
    role: Role


def _profile(db: Session, user: User) -> dict:
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "teams": accounts.team_list(db, user.id),
    }


@router.post("/auth/register", status_code=201)
def register(body: Register, request: Request, response: Response):
    email = body.email.casefold()
    accounts.throttle(request, email, "register")
    password_hash = accounts.PASSWORDS.hash(body.password)
    with write_session(get_engine()) as db:
        if db.exec(select(User.id).where(User.email == email)).first():
            raise HTTPException(409, "An account already uses that email.")
        user = User(
            email=email, display_name=body.display_name, password_hash=password_hash
        )
        db.add(user)
        db.flush()
        accounts.create_team(db, user.id, f"{user.display_name[:88]}'s workspace")
        accounts.start_session(db, request, response, user, "auth.register")
        return _profile(db, user)


@router.post("/auth/login")
def login(body: Login, request: Request, response: Response):
    email = body.email.casefold()
    accounts.throttle(request, email, "login")
    with Session(get_engine()) as db:
        user = db.exec(select(User).where(User.email == email)).first()
    if not accounts.verify_password(user, body.password):
        raise HTTPException(401, "Invalid email or password.")
    with write_session(get_engine()) as db:
        user = db.get(User, user.id)
        accounts.start_session(db, request, response, user, "auth.login")
        return _profile(db, user)


@router.post("/auth/refresh", status_code=204)
def refresh(request: Request, response: Response):
    accounts.rotate_session(request, response)


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response):
    accounts.end_session(request, response)


@router.get("/auth/me")
def me(user_id: UserId):
    with Session(get_engine()) as db:
        return _profile(db, db.get(User, user_id))


@router.post("/teams", status_code=201)
def create_team(body: TeamName, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        team = accounts.create_team(db, user_id, body.name)
        accounts.audit(db, request, user_id, "team.create", team_id=team.id)
        return {"id": team.id, "name": team.name, "role": Role.OWNER}


@router.patch("/teams/{team_id}")
def rename_team(team_id: UUID, body: TeamName, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        accounts.check_membership(db, user_id, team_id, MANAGERS)
        team = db.get(Team, team_id)
        team.name = body.name
        accounts.audit(db, request, user_id, "team.rename", team_id=team_id)
        return {"id": team.id, "name": team.name}


@router.get("/teams/{team_id}/members")
def members(team_id: UUID, user_id: UserId):
    with Session(get_engine()) as db:
        access = accounts.check_membership(db, user_id, team_id)
        rows = db.exec(
            select(User, TeamMember.role)
            .join(TeamMember, TeamMember.user_id == User.id)
            .where(TeamMember.team_id == team_id)
            .order_by(TeamMember.created_at, User.id)
        )
        return {
            "items": [
                {
                    "id": user.id,
                    "display_name": user.display_name,
                    "role": role,
                    **(
                        {"email": user.email}
                        if access.role in MANAGERS or user.id == user_id
                        else {}
                    ),
                }
                for user, role in rows
            ]
        }


def _manage_role(actor: Role, target: Role) -> None:
    if target == Role.OWNER or (actor == Role.ADMIN and target == Role.ADMIN):
        raise HTTPException(403, "You cannot manage this role.")


def _invite_row(invite: TeamInvite) -> dict:
    return invite.model_dump(exclude={"token_hash"}, mode="json")


@router.post("/teams/{team_id}/invites", status_code=201)
def invite_member(team_id: UUID, body: Invite, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        access = accounts.check_membership(db, user_id, team_id, MANAGERS)
        _manage_role(access.role, body.role)
        email = body.email.casefold()
        existing = db.exec(select(User.id).where(User.email == email)).first()
        if existing and db.get(TeamMember, (team_id, existing)):
            raise HTTPException(409, "That account is already a member.")
        for pending in db.exec(
            select(TeamInvite).where(
                TeamInvite.team_id == team_id,
                TeamInvite.email == email,
                TeamInvite.used_at.is_(None),
                TeamInvite.revoked_at.is_(None),
                TeamInvite.expires_at > now_ms(),
            )
        ):
            _manage_role(access.role, pending.role)
            pending.revoked_at = now_ms()
        token = token_urlsafe(32)
        invite = TeamInvite(
            team_id=team_id,
            email=email,
            role=body.role,
            token_hash=accounts.token_hash(token),
            expires_at=now_ms() + body.expires_in_hours * 3600_000,
        )
        db.add(invite)
        accounts.audit(
            db, request, user_id, "team.invite", team_id=team_id, target=str(invite.id)
        )
        return {**_invite_row(invite), "token": token}


@router.get("/teams/{team_id}/invites")
def invites(team_id: UUID, user_id: UserId, limit: int = Query(50, ge=1, le=100)):
    with Session(get_engine()) as db:
        accounts.check_membership(db, user_id, team_id, MANAGERS)
        return {
            "items": [
                _invite_row(i)
                for i in db.exec(
                    select(TeamInvite)
                    .where(TeamInvite.team_id == team_id)
                    .order_by(TeamInvite.created_at.desc(), TeamInvite.id)
                    .limit(limit)
                )
            ]
        }


@router.delete("/teams/{team_id}/invites/{invite_id}", status_code=204)
def revoke_invite(team_id: UUID, invite_id: UUID, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        access = accounts.check_membership(db, user_id, team_id, MANAGERS)
        invite = db.exec(
            select(TeamInvite).where(
                TeamInvite.id == invite_id, TeamInvite.team_id == team_id
            )
        ).first()
        if not invite:
            raise HTTPException(404, "Invitation not found.")
        _manage_role(access.role, invite.role)
        if invite.revoked_at is None and invite.used_at is None:
            invite.revoked_at = now_ms()
            accounts.audit(
                db,
                request,
                user_id,
                "team.revoke_invite",
                team_id=team_id,
                target=str(invite_id),
            )


@router.post("/teams/accept-invite")
def accept_invite(body: AcceptInvite, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        invite = db.exec(
            select(TeamInvite).where(
                TeamInvite.token_hash == accounts.token_hash(body.token),
                TeamInvite.expires_at > now_ms(),
                TeamInvite.used_at.is_(None),
                TeamInvite.revoked_at.is_(None),
            )
        ).first()
        user = db.get(User, user_id)
        if not invite or invite.email != user.email:
            raise HTTPException(
                404, "Invitation is invalid for this account or has expired."
            )
        if db.get(TeamMember, (invite.team_id, user_id)):
            raise HTTPException(409, "You are already a member.")
        invite.used_at = now_ms()
        db.add(TeamMember(team_id=invite.team_id, user_id=user_id, role=invite.role))
        accounts.audit(db, request, user_id, "team.join", team_id=invite.team_id)
        return {
            "id": invite.team_id,
            "name": db.get(Team, invite.team_id).name,
            "role": invite.role,
        }


def _managed_member(db, team_id, user_id, member_id):
    access = accounts.check_membership(db, user_id, team_id, MANAGERS)
    member = db.get(TeamMember, (team_id, member_id))
    if not member:
        raise HTTPException(404, "Member not found.")
    _manage_role(access.role, member.role)
    return access, member


@router.patch("/teams/{team_id}/members/{member_id}")
def change_role(
    team_id: UUID, member_id: UUID, body: MemberRole, request: Request, user_id: UserId
):
    with write_session(get_engine()) as db:
        access, member = _managed_member(db, team_id, user_id, member_id)
        _manage_role(access.role, body.role)
        member.role = body.role
        accounts.audit(
            db,
            request,
            user_id,
            "team.change_role",
            team_id=team_id,
            target=str(member_id),
        )
        return {"id": member_id, "role": member.role}


@router.delete("/teams/{team_id}/members/{member_id}", status_code=204)
def remove_member(team_id: UUID, member_id: UUID, request: Request, user_id: UserId):
    with write_session(get_engine()) as db:
        _, member = _managed_member(db, team_id, user_id, member_id)
        db.delete(member)
        accounts.audit(
            db,
            request,
            user_id,
            "team.remove_member",
            team_id=team_id,
            target=str(member_id),
        )


@router.get("/teams/{team_id}/audit")
def audit_log(
    team_id: UUID,
    user_id: UserId,
    limit: int = Query(50, ge=1, le=100),
    before_id: int | None = Query(None, ge=1),
):
    with Session(get_engine()) as db:
        accounts.check_membership(db, user_id, team_id, MANAGERS)
        query = (
            select(AuditLog, User.display_name)
            .join(User, User.id == AuditLog.actor_id)
            .where(AuditLog.team_id == team_id)
        )
        if before_id is not None:
            query = query.where(AuditLog.id < before_id)
        return {
            "items": [
                {**row.model_dump(mode="json"), "actor_name": name}
                for row, name in db.exec(
                    query.order_by(AuditLog.id.desc()).limit(limit)
                )
            ]
        }
