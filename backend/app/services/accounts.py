from dataclasses import dataclass
from hashlib import sha256
from secrets import token_urlsafe
from uuid import UUID, uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import HTTPException, Request, Response
from sqlalchemy import delete
from sqlmodel import Session, select

from ..config import settings
from ..db.session import get_engine, write_session
from ..db.teams import (
    AuditLog,
    AuthSession,
    AuthSigningKey,
    AuthThrottle,
    Role,
    Team,
    TeamMember,
    User,
)
from ..db.tenant import now_ms

ACCESS_COOKIE = "ms_access"
REFRESH_COOKIE = "ms_refresh"
ACCESS_SECONDS = 15 * 60
SESSION_SECONDS = 30 * 24 * 3600
ISSUER = "mediascribe"
PASSWORDS = PasswordHasher()
DUMMY_HASH = PASSWORDS.hash(token_urlsafe())
LOGIN_WINDOW_MS = 15 * 60_000


def token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def request_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def audit(
    db: Session,
    request: Request,
    user_id: UUID,
    action: str,
    *,
    team_id: UUID | None = None,
    target: str | None = None,
) -> None:
    db.add(
        AuditLog(
            team_id=team_id,
            actor_id=user_id,
            action=action,
            target=target,
            ip=request_ip(request),
        )
    )


def _key(db: Session) -> str:
    if settings.auth_signing_key:
        return settings.auth_signing_key.get_secret_value()
    return db.get(AuthSigningKey, 1).secret


def _claims(db: Session, token: str | None, kind: str) -> dict:
    if token:
        try:
            claims = jwt.decode(
                token,
                _key(db),
                algorithms=["HS256"],
                issuer=ISSUER,
                options={"require": ["sub", "sid", "jti", "iat", "exp", "kind"]},
            )
            if claims["kind"] == kind:
                return claims
        except jwt.InvalidTokenError:
            pass
    raise HTTPException(401, "Sign in to continue.")


def _session(db: Session, token: str | None, kind: str) -> tuple[AuthSession, dict]:
    claims = _claims(db, token, kind)
    auth = db.get(AuthSession, UUID(claims["sid"]))
    if (
        auth is None
        or str(auth.user_id) != claims["sub"]
        or auth.expires_at <= now_ms()
    ):
        raise HTTPException(401, "Session has expired.")
    return auth, claims


def current_user(request: Request, db: Session) -> UUID:
    session, _ = _session(db, request.cookies.get(ACCESS_COOKIE), "access")
    return session.user_id


def _set_cookies(db: Session, response: Response, auth: AuthSession) -> None:
    now = now_ms() // 1000
    secret = _key(db)
    end = auth.expires_at // 1000
    cookies = (
        (ACCESS_COOKIE, "access", uuid4(), min(end, now + ACCESS_SECONDS)),
        (REFRESH_COOKIE, "refresh", auth.refresh_id, end),
    )
    for name, kind, jti, exp in cookies:
        token = jwt.encode(
            {
                "iss": ISSUER,
                "sub": str(auth.user_id),
                "sid": str(auth.id),
                "jti": str(jti),
                "iat": now,
                "exp": exp,
                "kind": kind,
            },
            secret,
            algorithm="HS256",
        )
        response.set_cookie(
            name,
            token,
            max_age=max(0, exp - now),
            path="/api",
            secure=settings.frontend_origin.startswith("https://"),
            httponly=True,
            samesite="strict",
        )


def start_session(
    db: Session, request: Request, response: Response, user: User, action: str
) -> None:
    user.last_login_at = now_ms()
    db.exec(delete(AuthSession).where(AuthSession.expires_at <= user.last_login_at))
    auth = AuthSession(user_id=user.id, expires_at=now_ms() + SESSION_SECONDS * 1000)
    db.add(auth)
    audit(db, request, user.id, action)
    _set_cookies(db, response, auth)


def rotate_session(request: Request, response: Response) -> None:
    replayed = False
    with write_session(get_engine()) as db:
        auth, claims = _session(db, request.cookies.get(REFRESH_COOKIE), "refresh")
        if str(auth.refresh_id) != claims["jti"]:
            # Reject reused credentials and revoke the whole session family.
            db.delete(auth)
            audit(db, request, auth.user_id, "auth.refresh_reused")
            replayed = True
        else:
            auth.refresh_id = uuid4()
            _set_cookies(db, response, auth)
    if replayed:
        raise HTTPException(401, "This session has been revoked.")


def end_session(request: Request, response: Response) -> None:
    with write_session(get_engine()) as db:
        try:
            auth, claims = _session(db, request.cookies.get(REFRESH_COOKIE), "refresh")
            if claims["jti"] != str(auth.refresh_id):
                raise HTTPException(401)
        except HTTPException:
            try:
                auth, _ = _session(db, request.cookies.get(ACCESS_COOKIE), "access")
            except HTTPException:
                auth = None
        if auth:
            audit(db, request, auth.user_id, "auth.logout")
            db.delete(auth)
    for name in (ACCESS_COOKIE, REFRESH_COOKIE):
        response.delete_cookie(name, path="/api")


def throttle(request: Request, email: str, action: str) -> None:
    now = now_ms()
    buckets = [(f"{action}:ip:{request_ip(request)}", 30)]
    if action == "login":
        buckets.append((f"login:email:{token_hash(email)}", 10))
    with write_session(get_engine()) as db:
        db.exec(delete(AuthThrottle).where(AuthThrottle.window_ends_at <= now))
        for key, limit in buckets:
            bucket = db.get(AuthThrottle, key)
            if bucket and bucket.attempts >= limit:
                seconds = (bucket.window_ends_at - now + 999) // 1000
                raise HTTPException(
                    429,
                    "Too many attempts. Try again later.",
                    headers={"Retry-After": str(seconds)},
                )
            if bucket:
                bucket.attempts += 1
            else:
                db.add(
                    AuthThrottle(
                        key=key, attempts=1, window_ends_at=now + LOGIN_WINDOW_MS
                    )
                )


def verify_password(user: User | None, password: str) -> bool:
    try:
        return (
            PASSWORDS.verify(user.password_hash if user else DUMMY_HASH, password)
            and user is not None
        )
    except VerificationError:
        return False


def create_team(db: Session, user_id: UUID, name: str) -> Team:
    team = Team(name=name)
    db.add(team)
    db.flush()
    db.add(TeamMember(team_id=team.id, user_id=user_id, role=Role.OWNER))
    return team


def team_list(db: Session, user_id: UUID) -> list[dict]:
    rows = db.exec(
        select(Team, TeamMember.role)
        .join(TeamMember, TeamMember.team_id == Team.id)
        .where(TeamMember.user_id == user_id)
        .order_by(TeamMember.created_at, Team.id)
    )
    return [{"id": team.id, "name": team.name, "role": role} for team, role in rows]


@dataclass(frozen=True)
class TeamAccess:
    team_id: UUID
    user_id: UUID
    role: Role


def check_membership(
    db: Session, user_id: UUID, team_id: UUID, roles: set[Role] | None = None
) -> TeamAccess:
    member = db.get(TeamMember, (team_id, user_id))
    if not member:
        raise HTTPException(404, "Workspace not found.")
    if roles is not None and member.role not in roles:
        raise HTTPException(403, "Your workspace role cannot perform this action.")
    return TeamAccess(team_id, user_id, member.role)
