from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import (
    ExportRecord,
    Glossary,
    Job,
    JobStage,
    JobStatus,
    JobType,
    MediaAsset,
    TranscriptSegment,
    Translation,
)
from app.db.session import get_engine, write_session
from app.db.teams import ShareLink, TeamInvite
from app.db.tenant import LEGACY_TEAM_ID, now_ms
from app.db.usage import UsageRecord
from app.main import app
from app.models import Meeting
from app.providers.llm import OpenAICompatibleProvider
from app.services.accounts import ACCESS_COOKIE, REFRESH_COOKIE
from app.services.usage import usage_scope
from fastapi.testclient import TestClient
from sqlmodel import Session, select

API = "/api/v1"
PASSWORD = "workspace-test-password"


@pytest.fixture
def workspace_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "workspaces.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_origin", "http://localhost:5173")
    get_engine.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    yield tmp_path
    get_engine().dispose()
    get_engine.cache_clear()


def register(client: TestClient, name: str) -> dict:
    response = client.post(
        API + "/auth/register",
        json={
            "email": f"{name}@example.com",
            "display_name": name,
            "password": PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def add_member(
    owner: TestClient, member: TestClient, profile: dict, team: str, role: str
) -> dict:
    invite = owner.post(
        f"{API}/teams/{team}/invites", json={"email": profile["email"], "role": role}
    )
    assert invite.status_code == 201, invite.text
    result = member.post(
        API + "/teams/accept-invite", json={"token": invite.json()["token"]}
    )
    assert result.status_code == 200, result.text
    return invite.json()


def make_media(team_id: str, path: Path, *, failed: bool = False) -> dict:
    path.write_bytes(b"audio-test")
    team = UUID(team_id)
    with write_session(get_engine()) as db:
        asset = MediaAsset(
            team_id=team,
            filename="clip.wav",
            storage_path=str(path),
            size_bytes=10,
            sha256="sha",
        )
        meeting = Meeting(
            team_id=team,
            title="Private notes",
            transcript_text="Private team transcript",
            summary_markdown="Private meeting summary",
            done=True,
            final_received=True,
        )
        glossary = Glossary(
            team_id=team, name="Private terms", source_lang="zh", target_lang="en"
        )
        db.add_all([asset, meeting, glossary])
        db.flush()
        job = Job(
            team_id=team,
            asset_id=asset.id,
            meeting_id=meeting.id,
            glossary_id=glossary.id,
            type=JobType.TRANSCRIBE,
            idempotency_key=str(uuid4()),
            status=JobStatus.FAILED if failed else JobStatus.DONE,
            stage=JobStatus.TRANSCRIBING,
            language="zh",
            title="Private job",
            revision=0,
            audio_frames=960_000,
            segment_count=1,
            created_at=1000,
            updated_at=3000,
            error_code="ERR_MEDIA" if failed else None,
        )
        db.add(job)
        db.flush()
        db.add(
            JobStage(
                job_id=job.id,
                stage=JobStatus.TRANSCRIBING,
                status="DONE",
                started_at=1100,
                finished_at=2100,
            )
        )
        segment = TranscriptSegment(
            job_id=job.id, position=0, text="Owned transcript", start_ms=0, end_ms=1000
        )
        db.add(segment)
        db.flush()
        translation = Translation(
            job_id=job.id,
            segment_id=segment.id,
            target_lang="en",
            model="stub",
            cache_key="cache",
            translated_text="Owned translation",
        )
        export = ExportRecord(
            job_id=job.id,
            format="txt",
            filename="clip.txt",
            storage_path=str(path),
            mime_type="text/plain",
            size_bytes=10,
            sha256="sha",
            expires_at=now_ms() + 60_000,
        )
        db.add_all([translation, export])
        db.flush()
        return {
            key: str(row.id)
            for key, row in [
                ("asset", asset),
                ("meeting", meeting),
                ("glossary", glossary),
                ("job", job),
                ("segment", segment),
                ("translation", translation),
                ("export", export),
            ]
        }


def test_sessions_rotation_logout_and_limit(workspace_db):
    client, replay = TestClient(app), TestClient(app)
    assert client.get(API + "/jobs").status_code == 401
    invalid = client.post(
        API + "/auth/register",
        json={
            "email": "account@example.com",
            "display_name": "account",
            "password": "short",
        },
    )
    assert invalid.status_code == 422 and '"short"' not in invalid.text
    me = register(client, "account")
    original = client.cookies.get(REFRESH_COOKIE)
    client.cookies.delete(ACCESS_COOKIE)
    assert client.get(API + "/auth/me").status_code == 401
    assert client.post(API + "/auth/refresh").status_code == 204
    assert client.cookies.get(REFRESH_COOKIE) != original
    assert client.get(API + "/auth/me").json()["id"] == me["id"]
    replay.cookies.set(REFRESH_COOKIE, original)
    assert replay.post(API + "/auth/refresh").status_code == 401
    assert client.get(API + "/auth/me").status_code == 401
    assert (
        client.post(
            API + "/auth/login", json={"email": me["email"], "password": PASSWORD}
        ).status_code
        == 200
    )
    assert (
        client.post(
            API + "/auth/logout", headers={"Origin": "https://untrusted.example"}
        ).status_code
        == 403
    )
    assert client.get(API + "/auth/me").status_code == 200
    assert client.post(API + "/auth/logout").status_code == 204
    assert client.post(API + "/auth/refresh").status_code == 401
    for _ in range(9):
        assert (
            client.post(
                API + "/auth/login", json={"email": me["email"], "password": "wrong"}
            ).status_code
            == 401
        )
    limited = client.post(
        API + "/auth/login", json={"email": me["email"], "password": "wrong"}
    )
    assert limited.status_code == 429 and limited.headers["retry-after"]


def test_team_isolation_and_role_changes(workspace_db):
    owner, outsider, viewer, admin = (TestClient(app) for _ in range(4))
    a, b, c, d = (
        register(client, name)
        for client, name in [
            (owner, "owner"),
            (outsider, "outsider"),
            (viewer, "viewer"),
            (admin, "admin"),
        ]
    )
    team = a["teams"][0]["id"]
    other_team = b["teams"][0]["id"]
    owner.headers["X-Team-ID"] = team
    records = make_media(team, workspace_db / "private.wav")
    other = make_media(other_team, workspace_db / "other.wav")
    job, asset, meeting, glossary = (
        records[key] for key in ["job", "asset", "meeting", "glossary"]
    )
    paths = [
        f"{API}/assets/{asset}",
        f"{API}/assets/{asset}/media",
        f"{API}/jobs/{job}",
        f"{API}/jobs/{job}/events",
        f"{API}/jobs/{job}/segments",
        f"{API}/jobs/{job}/translations",
        f"{API}/jobs/{job}/revisions",
        f"{API}/jobs/{job}/exports/srt",
        f"{API}/exports/{records['export']}/download",
        f"{API}/glossaries/{glossary}",
        f"{API}/glossaries/{glossary}/terms/export",
        f"/api/meetings/{meeting}",
        f"/api/meetings/{meeting}/export",
        f"/api/meetings/{meeting}/summary-prompt",
    ]
    for path in paths:
        assert outsider.get(path).status_code == 404, path
    assert outsider.get(API + "/jobs", params={"team_id": team}).status_code == 404
    assert outsider.get(API + "/jobs").json()["items"][0]["id"] == other["job"]
    assert outsider.post("/api/meetings/sync", json={"ids": [meeting]}).json() == []
    assert (
        outsider.patch(
            f"{API}/segments/{records['segment']}", json={"text": "changed"}
        ).status_code
        == 404
    )
    assert (
        outsider.patch(
            f"{API}/translations/{records['translation']}",
            json={"translated_text": "changed"},
        ).status_code
        == 404
    )
    assert (
        owner.post(API + "/jobs", json={"asset_id": other["asset"]}).status_code == 404
    )
    assert (
        owner.post(
            API + "/jobs", json={"asset_id": asset, "glossary_id": other["glossary"]}
        ).status_code
        == 404
    )
    assert (
        owner.post(
            f"{API}/jobs/{job}/translate",
            json={"target_lang": "es", "glossary_id": other["glossary"]},
        ).status_code
        == 404
    )

    invite = add_member(owner, viewer, c, team, "VIEWER")
    assert (
        viewer.post(
            API + "/teams/accept-invite", json={"token": invite["token"]}
        ).status_code
        == 404
    )
    viewer.headers["X-Team-ID"] = team
    add_member(owner, admin, d, team, "ADMIN")
    assert viewer.get(f"{API}/jobs/{job}").status_code == 200
    media_url = f"{API}/assets/{asset}/media"
    assert viewer.get(media_url).content == b"audio-test"
    partial = viewer.get(media_url, headers={"Range": "bytes=1-3"})
    assert partial.status_code == 206 and partial.content == b"udi"
    assert partial.headers["content-range"] == "bytes 1-3/10"
    assert viewer.get(media_url, headers={"Range": "bytes=-2"}).content == b"st"
    missing = viewer.get(media_url, headers={"Range": "bytes=10-"})
    assert missing.status_code == 416 and missing.headers["content-range"] == "bytes */10"
    assert viewer.get(media_url, headers={"Range": "bytes=1-3", "If-Range": '"old"'}).content == b"audio-test"
    assert outsider.get(media_url, headers={"Range": "bytes=0-2"}).status_code == 404
    assert viewer.get(f"{API}/jobs/{job}/exports/srt").status_code == 200
    assert len(viewer.get(f"{API}/jobs/{job}/exports").json()["items"]) == 1
    assert (
        viewer.post(f"{API}/jobs/{job}/exports", json={"format": "srt"}).status_code
        == 403
    )
    assert (
        viewer.put(
            f"/api/meetings/{meeting}/title", json={"title": "Changed"}
        ).status_code
        == 403
    )
    assert viewer.post(API + "/shares", json={"job_id": job}).status_code == 403
    assert viewer.get(f"{API}/teams/{team}/audit").status_code == 403
    owner_user = a["id"]
    viewer_user = c["id"]
    assert admin.delete(f"{API}/teams/{team}/members/{owner_user}").status_code == 403
    assert (
        admin.patch(
            f"{API}/teams/{team}/members/{viewer_user}", json={"role": "ADMIN"}
        ).status_code
        == 403
    )
    assert (
        admin.patch(
            f"{API}/teams/{team}/members/{viewer_user}", json={"role": "EDITOR"}
        ).status_code
        == 200
    )
    assert (
        viewer.put(
            f"/api/meetings/{meeting}/title", json={"title": "Changed"}
        ).status_code
        == 200
    )
    audit = owner.get(f"{API}/teams/{team}/audit").json()["items"]
    assert any(row["action"] == "team.change_role" for row in audit)
    assert any(
        row["action"] == "PUT /api/meetings/{mid}/title" and row["target"] == meeting
        for row in audit
    )
    assert admin.delete(f"{API}/teams/{team}/members/{viewer_user}").status_code == 204
    assert viewer.get(f"{API}/jobs/{job}").status_code == 404


def test_invite_identity_revocation_and_expiry(workspace_db):
    owner, invitee, wrong = (TestClient(app) for _ in range(3))
    a, b, _ = (
        register(client, name)
        for client, name in [(owner, "owner"), (invitee, "invitee"), (wrong, "wrong")]
    )
    team = a["teams"][0]["id"]
    path = f"{API}/teams/{team}/invites"
    invite_body = {"email": b["email"], "role": "EDITOR"}
    invitation = owner.post(path, json=invite_body).json()
    token = {"token": invitation["token"]}
    assert wrong.post(API + "/teams/accept-invite", json=token).status_code == 404
    assert owner.delete(path + "/" + invitation["id"]).status_code == 204
    assert invitee.post(API + "/teams/accept-invite", json=token).status_code == 404
    invitation = owner.post(path, json=invite_body).json()
    with write_session(get_engine()) as db:
        db.get(TeamInvite, UUID(invitation["id"])).expires_at = now_ms() - 1
    assert (
        invitee.post(
            API + "/teams/accept-invite", json={"token": invitation["token"]}
        ).status_code
        == 404
    )


def test_admin_cannot_replace_an_owner_invitation_for_admin_role(workspace_db):
    owner, admin, invitee = (TestClient(app) for _ in range(3))
    team = register(owner, "owner")["teams"][0]["id"]
    add_member(owner, admin, register(admin, "admin"), team, "ADMIN")
    email = register(invitee, "invitee")["email"]
    path = f"{API}/teams/{team}/invites"
    invitation = owner.post(path, json={"email": email, "role": "ADMIN"})
    assert invitation.status_code == 201

    replacement = admin.post(path, json={"email": email, "role": "VIEWER"})
    assert replacement.status_code == 403
    accepted = invitee.post(
        API + "/teams/accept-invite", json={"token": invitation.json()["token"]}
    )
    assert accepted.status_code == 200 and accepted.json()["role"] == "ADMIN"


def test_revoking_a_published_meeting_blocks_stale_sync(workspace_db):
    owner, guest, other_account = (TestClient(app) for _ in range(3))
    profile = register(owner, "owner")
    team = profile["teams"][0]["id"]
    other_team = owner.post(API + "/teams", json={"name": "Other workspace"}).json()["id"]
    add_member(owner, other_account, register(other_account, "editor"), team, "EDITOR")
    meeting_id = str(uuid4())
    path = f"/api/meetings/{meeting_id}/publish"
    payload = {
        "title": "Local notes",
        "transcript": "Local transcript",
        "owner_token": "a" * 64,
    }
    headers = {"X-Expected-Account-ID": profile["id"], "X-Team-ID": team}
    assert other_account.post(path, json=payload, headers=headers).status_code == 409
    assert owner.post(path, json=payload, headers=headers).status_code == 200
    share = owner.post(API + "/shares", json={"meeting_id": meeting_id}, headers=headers)
    assert share.status_code == 201
    token = {"token": share.json()["token"]}
    assert guest.post(API + "/shares/resolve", json=token).status_code == 200

    updates = {**payload, "transcript": "Edited transcript"}
    sync = {"params": {"existing_only": True}, "json": updates, "headers": headers}
    assert owner.post(path, **sync).status_code == 200
    resolved = guest.post(API + "/shares/resolve", json=token)
    assert resolved.json()["transcript"] == "Edited transcript"
    assert owner.delete(path, headers={"X-Team-ID": other_team}).status_code == 404
    assert owner.delete(path, headers=headers).status_code == 200
    assert owner.post(path, **sync).status_code == 410
    assert guest.post(API + "/shares/resolve", json=token).status_code == 404


def test_public_read_only_links(workspace_db):
    owner, guest, outsider = (TestClient(app) for _ in range(3))
    team = register(owner, "owner")["teams"][0]["id"]
    register(outsider, "outsider")
    ids = make_media(team, workspace_db / "clip.wav")
    for key in ("job", "meeting"):
        response = owner.post(
            API + "/shares", json={f"{key}_id": ids[key], "expires_in_hours": 1}
        )
        assert response.status_code == 201, response.text
        share = response.json()
        public_body = {"token": share["token"]}
        assert outsider.delete(f"{API}/shares/{share['id']}").status_code == 404
        resolved = guest.post(API + "/shares/resolve", json=public_body)
        assert resolved.status_code == 200
        assert "no-store" in resolved.headers["cache-control"]
        data = resolved.json()
        assert (
            "job_id" not in data and "meeting_id" not in data and "team_id" not in data
        )
        if key == "meeting":
            assert data["transcript"] == "Private team transcript"
        else:
            assert data["segments"][0]["text"] == "Owned transcript"
        assert guest.get(f"/api/meetings/{ids['meeting']}").status_code == 401
        assert guest.post(f"{API}/jobs/{ids['job']}/cancel").status_code == 401
        managed = owner.get(API + "/shares").json()["items"]
        assert all("token" not in item and "token_hash" not in item for item in managed)
        if key == "job":
            assert owner.delete(f"{API}/shares/{share['id']}").status_code == 204
        else:
            with write_session(get_engine()) as db:
                db.get(ShareLink, UUID(share["id"])).expires_at = now_ms() - 1
        assert guest.post(API + "/shares/resolve", json=public_body).status_code == 404
        assert owner.get(f"/api/meetings/{ids['meeting']}").status_code == 200


def test_provider_usage_matches_team_dashboard(workspace_db, monkeypatch):
    a, b = TestClient(app), TestClient(app)
    team = register(a, "owner")["teams"][0]["id"]
    other_team = register(b, "outsider")["teams"][0]["id"]
    ids = make_media(team, workspace_db / "done.wav")
    make_media(team, workspace_db / "failed.wav", failed=True)
    make_media(other_team, workspace_db / "other.wav")
    monkeypatch.setattr(settings, "llm_input_usd_per_million_tokens", Decimal("1.25"))
    monkeypatch.setattr(settings, "llm_output_usd_per_million_tokens", Decimal("2"))
    provider = OpenAICompatibleProvider("https://provider.example", "stub", "", 5)
    provider.close()
    provider._client = httpx.Client(
        base_url="https://provider.example",
        transport=httpx.MockTransport(
            lambda _: httpx.Response(
                200,
                json={
                    "choices": [
                        {"message": {"content": "A result"}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 25},
                },
            )
        ),
    )
    try:
        with usage_scope(UUID(team), "SUMMARIZING", job_id=UUID(ids["job"])):
            assert (
                provider.chat([{"role": "user", "content": "text"}], max_tokens=32)
                == "A result"
            )
    finally:
        provider.close()
    with Session(get_engine()) as db:
        usage = db.exec(select(UsageRecord)).one()
        assert usage.team_id == UUID(team) and usage.job_id == UUID(ids["job"])
        assert usage.cost_microusd == 175
    report = a.get(API + "/dashboard/summary").json()
    assert report["jobs"] == {
        "total": 2,
        "done": 1,
        "failed": 1,
        "canceled": 0,
        "success_rate": 0.5,
        "media_duration_ms": 120_000,
    }
    assert report["latency"] == {"samples": 2, "p50_ms": 2000, "p95_ms": 2000}
    assert report["failure_reasons"] == [{"code": "ERR_MEDIA", "count": 1}]
    assert report["stages"] == [
        {"stage": "TRANSCRIBING", "samples": 2, "p50_ms": 1000, "p95_ms": 1000}
    ]
    assert report["usage"]["cost_microusd"] == usage.cost_microusd
    assert report["usage"]["cost_microusd_per_media_minute"] == 88
    assert report["usage"]["providers"][0]["input_tokens"] == usage.input_tokens
    outsider_report = b.get(API + "/dashboard/summary").json()
    assert (
        outsider_report["jobs"]["total"] == 1 and outsider_report["usage"]["calls"] == 0
    )
    assert b.get("/api/dashboard/stats").json()["all_time"]["total_summaries"] == 1
    assert a.get("/api/dashboard/stats").json()["all_time"]["total_summaries"] == 2


def test_imported_workspace_requires_explicit_membership(workspace_db):
    ids = make_media(str(LEGACY_TEAM_ID), workspace_db / "legacy.wav")
    client = TestClient(app)
    me = register(client, "new")
    assert all(team["id"] != str(LEGACY_TEAM_ID) for team in me["teams"])
    assert client.get(f"{API}/jobs/{ids['job']}").status_code == 404
    assert (
        client.get(API + "/jobs", params={"team_id": LEGACY_TEAM_ID}).status_code == 404
    )
