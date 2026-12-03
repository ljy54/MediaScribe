import json
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import Job, JobStatus, JobType, MediaAsset, TranscriptSegment
from app.db.knowledge import KnowledgeChunk
from app.db.session import get_engine, write_session
from app.main import app
from app.models import Meeting, MeetingChunk
from app.providers.llm import LLMError
from app.services.knowledge_index import sync_workspace
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select

API = "/api/v1"


@pytest.fixture
def knowledge_db(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "knowledge.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(settings, "kb_answer_mode", "extractive")
    monkeypatch.setattr(settings, "kb_embedding_base_url", None)
    get_engine.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    try:
        yield config
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def account(client, name):
    result = client.post(
        API + "/auth/register",
        json={
            "email": f"{name}@example.com",
            "display_name": name,
            "password": "knowledge-test-password",
        },
    )
    assert result.status_code == 201, result.text
    profile = result.json()
    team = profile["teams"][0]["id"]
    client.headers["X-Team-ID"] = team
    return UUID(team), profile


def seed_job(team, title, passages, *, summary=None):
    with write_session(get_engine()) as db:
        asset = MediaAsset(
            team_id=team,
            filename="sample.wav",
            storage_path="sample.wav",
            size_bytes=10,
            sha256="hash",
        )
        db.add(asset)
        db.flush()
        job = Job(
            team_id=team,
            asset_id=asset.id,
            type=JobType.TRANSCRIBE,
            title=title,
            status=JobStatus.DONE,
            stage=JobStatus.SUMMARIZING,
            idempotency_key=str(uuid4()),
            summary_markdown=summary,
            segment_count=len(passages),
            audio_frames=160_000,
        )
        db.add(job)
        db.flush()
        segment_ids = []
        for index, phrase in enumerate(passages):
            segment = TranscriptSegment(
                job_id=job.id,
                position=index,
                text=phrase,
                start_ms=1000 + index * 2000,
                end_ms=2800 + index * 2000,
            )
            db.add(segment)
            db.flush()
            segment_ids.append(segment.id)
        return job.id, segment_ids


def events(response):
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    return [
        (rows[0][7:], json.loads(rows[1][6:]))
        for record in response.text.strip().split("\n\n")
        if (rows := record.splitlines())
    ]


def ask(client, question):
    return events(client.post(API + "/kb/query", json={"question": question}))


def test_hybrid_index_isolation_citations_and_invalidation(knowledge_db):
    owner, outside = TestClient(app), TestClient(app)
    team, _ = account(owner, "owner")
    other, _ = account(outside, "other")
    phases = ["曙光演练发布窗口定在周五下午三点。", "演练通知由林清发送。"]
    source, ids = seed_job(team, "曙光演练", phases, summary="演练纪要确认了发布日期。")
    seed_job(other, "曙光演练", ["曙光演练发布窗口定在周四上午九点。其他团队密钥。"])
    assert owner.post(API + "/kb/sync").status_code == 202
    assert sync_workspace(other)["indexed"] == 1
    status = owner.get(API + "/kb/status").json()
    assert (
        status["indexed_sources"] == 1
        and status["pending_sources"] == 0
        and status["chunks"] == 2
    )
    records = ask(owner, "曙光演练的发布窗口是什么时候？")
    claims = [body for kind, body in records if kind == "claim"]
    assert len(claims) == 1
    cited = claims[0]["citation"]
    assert "周五下午三点" in claims[0]["text"]
    assert (
        cited["job_id"] == str(source)
        and cited["start_ms"] == 1000
        and cited["segment_id"] == ids[0]
    )
    assert cited["excerpt"] in phases
    second = next(
        body["citation"]
        for kind, body in ask(owner, "演练通知由谁发送？")
        if kind == "claim"
    )
    assert second["start_ms"] == 3000 and second["segment_id"] == ids[1]
    assert "周四" not in str(records)
    assert "周五" not in str(ask(outside, "曙光演练发布窗口几点？"))
    assert any(kind == "refusal" for kind, _ in ask(owner, "水星地壳厚度是多少？"))

    with write_session(get_engine()) as db:
        db.get(TranscriptSegment, ids[0]).text = "曙光演练发布窗口定在周六下午两点。"
    assert owner.get(API + "/kb/status").json()["pending_sources"] == 1
    assert "周五" not in str(ask(owner, "曙光演练发布窗口几点？"))
    assert sync_workspace(team)["indexed"] == 1
    assert "周六下午两点" in str(ask(owner, "曙光演练发布窗口几点？"))
    assert sync_workspace(team)["indexed"] == 0

    with write_session(get_engine()) as db:
        db.delete(db.get(Job, source))
    assert owner.get(API + "/kb/status").json()["chunks"] == 0
    assert "周六" not in str(ask(owner, "曙光演练发布窗口几点？"))
    with Session(get_engine()) as db:
        assert db.scalar(text("SELECT count(*) FROM kb_fts")) == 1


def test_legacy_meeting_time_and_migration_round_trip(knowledge_db):
    reviewer = TestClient(app)
    team, _ = account(reviewer, "operator")
    with write_session(get_engine()) as db:
        row = Meeting(
            team_id=team,
            title="Harbor handoff",
            done=True,
            final_received=True,
            transcript_text="Harbor handoff packaging owner is Priya.",
        )
        db.add(row)
        db.flush()
        mid = row.id
        db.add(
            MeetingChunk(
                meeting_id=mid,
                chunk_index=0,
                path="mock.webm",
                audio_seconds=5,
                text=row.transcript_text,
                segments_json=json.dumps(
                    [
                        {"start": 0.5, "end": 3.5, "text": row.transcript_text},
                    ]
                ),
            )
        )
    assert sync_workspace(team)["indexed"] == 1
    claim = next(
        body
        for kind, body in ask(reviewer, "Who is the Harbor handoff packaging owner?")
        if kind == "claim"
    )
    assert claim["citation"]["meeting_id"] == str(mid)
    assert claim["citation"]["start_ms"] == 500 and claim["citation"]["end_ms"] == 3500
    command.downgrade(knowledge_db, "0005_team_workspaces")
    command.upgrade(knowledge_db, "head")
    command.check(knowledge_db)
    assert sync_workspace(team)["indexed"] == 1


def test_model_quote_validation_and_embedding_vectors(knowledge_db, monkeypatch):
    from app.providers.embeddings import CompatibleEmbeddings
    from app.services import knowledge_search

    class StubResponse:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "data": [
                    {"index": 1, "embedding": [0, 2]},
                    {"index": 0, "embedding": [3, 4]},
                ]
            }

    monkeypatch.setattr(
        "app.providers.embeddings.httpx.post", lambda *a, **k: StubResponse()
    )
    adapter = CompatibleEmbeddings("https://embed.example/v1", "fixture", "")
    import numpy as np

    vectors = [
        np.frombuffer(vector, dtype="<f4") for vector in adapter.embed(["one", "two"])
    ]
    assert vectors[0].tolist() == pytest.approx([0.6, 0.8])
    assert vectors[1].tolist() == pytest.approx([0.0, 1.0])

    client = TestClient(app)
    team, _ = account(client, "model")
    sentence = "Mosaic release owner is Emma."
    seed_job(team, "Mosaic release", [sentence])
    sync_workspace(team)

    class StubLLM:
        def chat(self, messages, *, max_tokens):
            assert "verbatim excerpt" in messages[0]["content"]
            return json.dumps(
                {
                    "claims": [
                        {
                            "text": "The release owner is Emma.",
                            "source": 1,
                            "quote": sentence,
                        },
                        {
                            "text": "A fabricated date.",
                            "source": 1,
                            "quote": "A fabricated excerpt.",
                        },
                        {"text": "Fake source.", "source": 999, "quote": sentence},
                    ]
                }
            )

    from app.services import knowledge_index

    class SemanticFixture:
        semantic = True
        key = "semantic-fixture"

        def embed(self, texts):
            return [
                np.array(
                    [0.0, 1.0] if "emergency" in item.casefold() else [1.0, 0.0],
                    dtype="<f4",
                ).tobytes()
                for item in texts
            ]

    class UnavailableEmbeddings(SemanticFixture):
        def embed(self, texts):
            raise LLMError("fixture outage", retryable=True)

    # Index a new source during the outage, and serve it via FTS before vectors recover.
    seed_job(team, "Emergency process", ["The emergency fallback owner is Priya."])
    monkeypatch.setattr(
        knowledge_index, "get_embedding_provider", UnavailableEmbeddings
    )
    monkeypatch.setattr(
        knowledge_search, "get_embedding_provider", UnavailableEmbeddings
    )
    assert sync_workspace(team)["failed"] == 2
    assert any(
        kind == "claim" and "Priya" in claim["text"]
        for kind, claim in ask(client, "Who is the emergency fallback owner?")
    )

    monkeypatch.setattr(knowledge_index, "get_embedding_provider", SemanticFixture)
    monkeypatch.setattr(knowledge_search, "get_embedding_provider", SemanticFixture)
    assert sync_workspace(team)["indexed"] == 2
    monkeypatch.setattr(settings, "kb_answer_mode", "model")
    monkeypatch.setattr(knowledge_search, "get_llm_provider", StubLLM)
    result = ask(client, "Identify the approver.")
    assert [body["text"] for kind, body in result if kind == "claim"] == [
        "The release owner is Emma."
    ]
    assert result[-1] == ("done", {"mode": "model", "answered": True})


def test_agent_confirms_once_undoes_and_protects_concurrent_changes(knowledge_db):
    owner, member, outsider = TestClient(app), TestClient(app), TestClient(app)
    team, _ = account(owner, "owner")
    _, viewer = account(member, "viewer")
    other, _ = account(outsider, "outsider")
    invitation = owner.post(
        f"{API}/teams/{team}/invites", json={"email": viewer["email"], "role": "VIEWER"}
    ).json()
    assert (
        member.post(
            API + "/teams/accept-invite", json={"token": invitation["token"]}
        ).status_code
        == 200
    )
    member.headers["X-Team-ID"] = str(team)
    source, ids = seed_job(
        team, "Release handoff", ["TODO: Prepare the release rollout checklist."]
    )
    foreign, _ = seed_job(other, "Other team", ["TODO: Private materials."])
    sync_workspace(team)
    sync_workspace(other)

    assert member.get(API + "/kb/status").status_code == 200
    assert member.post(API + "/kb/sync").status_code == 403
    assert member.get(API + "/action-items").json()["items"] == []
    assert (
        member.post(
            API + "/action-proposals/create", json={"title": "Blocked activity"}
        ).status_code
        == 403
    )
    assert (
        owner.post(
            API + "/action-proposals/extract", json={"job_id": str(foreign)}
        ).status_code
        == 404
    )

    drafted = owner.post(
        API + "/action-proposals/extract", json={"job_id": str(source)}
    )
    assert drafted.status_code == 200, drafted.text
    proposal = drafted.json()["proposal"]
    assert proposal and proposal["state"] == "PENDING"
    assert owner.get(API + "/action-items").json()["items"] == []
    assert (
        outsider.post(f"{API}/action-proposals/{proposal['id']}/confirm").status_code
        == 404
    )
    assert (
        member.post(f"{API}/action-proposals/{proposal['id']}/confirm").status_code
        == 403
    )
    confirm = f"{API}/action-proposals/{proposal['id']}/confirm"
    assert owner.post(confirm).json()["state"] == "APPLIED"
    assert owner.post(confirm).json()["state"] == "APPLIED"
    items = member.get(API + "/action-items").json()["items"]
    assert (
        len(items) == 1
        and items[0]["title"] == "Prepare the release rollout checklist."
    )
    assert outsider.get(API + "/action-items").json()["items"] == []

    item = items[0]
    statuses = []
    for state in ("DOING", "DONE"):
        response = owner.post(
            API + "/action-proposals/status",
            json={
                "item_id": item["id"],
                "status": state,
                "version": item["version"],
            },
        )
        assert response.status_code == 201
        statuses.append(response.json()["id"])
    assert (
        owner.post(f"{API}/action-proposals/{statuses[0]}/confirm").status_code == 200
    )
    assert (
        owner.post(f"{API}/action-proposals/{statuses[1]}/confirm").status_code == 409
    )
    assert (
        owner.post(f"{API}/action-proposals/{proposal['id']}/undo").status_code == 409
    )
    assert (
        owner.post(f"{API}/action-proposals/{statuses[0]}/undo").json()["state"]
        == "UNDONE"
    )
    assert member.get(API + "/action-items").json()["items"][0]["status"] == "TODO"

    manual = owner.post(
        API + "/action-proposals/create",
        json={
            "title": "Reversible item",
            "owner_name": "Ada",
            "due_date": "2026-12-03",
        },
    ).json()["id"]
    assert owner.post(f"{API}/action-proposals/{manual}/confirm").status_code == 200
    assert owner.post(f"{API}/action-proposals/{manual}/undo").status_code == 200
    assert owner.post(f"{API}/action-proposals/{manual}/undo").status_code == 200
    assert len(owner.get(API + "/action-items").json()["items"]) == 1

    with write_session(get_engine()) as db:
        db.get(TranscriptSegment, ids[0]).text = "TODO: Re-upload corrected subtitles."
    assert sync_workspace(team)["indexed"] == 1
    pending = owner.post(
        API + "/action-proposals/extract", json={"job_id": str(source)}
    ).json()["proposal"]
    assert pending
    with write_session(get_engine()) as db:
        db.delete(db.get(Job, source))
    assert (
        owner.post(f"{API}/action-proposals/{pending['id']}/confirm").status_code == 409
    )
    with Session(get_engine()) as db:
        assert not db.exec(
            select(KnowledgeChunk).where(
                KnowledgeChunk.id == pending["operations"][0]["chunk_id"]
            )
        ).first()

    audit = owner.get(f"{API}/teams/{team}/audit", params={"limit": 100}).json()[
        "items"
    ]
    names = [row["action"] for row in audit]
    assert {
        "agent.search_meetings",
        "agent.get_transcript_segment",
        "agent.create_action_item",
        "agent.update_action_status",
        "agent.undo_proposal",
    }.issubset(names)
    assert names.count("agent.create_action_item") == 2


def test_extracts_existing_summary_markdown_formats(knowledge_db):
    client = TestClient(app)
    team, _ = account(client, "minutes")
    summary = (
        "### Action items\n"
        "| # | Action | Owner | Deadline |\n"
        "|---|---|---|---|\n"
        "| 1 | Confirm captions | Priya Shah | 2026-12-18 |\n"
        "| 2 | Publish release notes | 未指定 | 待定 |\n"
        "### Notes\n"
        "- Additional context only.\n"
    )
    job_id, _ = seed_job(team, "Final cut", [], summary=summary)
    seed_job(
        team,
        "Sprint",
        [],
        summary="### 行动项\n- **陈琳** — 核对交付清单 — *2026-12-19*",
    )
    sync_workspace(team)
    manual = client.post(
        API + "/action-proposals/extract", json={"job_id": str(job_id)}
    ).json()["proposal"]
    actions = manual["operations"]
    assert [(row["title"], row["owner_name"], row["due_date"]) for row in actions] == [
        ("Confirm captions", "Priya Shah", "2026-12-18"),
        ("Publish release notes", None, None),
    ]
    all_drafts = client.post(API + "/action-proposals/extract", json={}).json()[
        "proposal"
    ]["operations"]
    assert ("核对交付清单", "陈琳", "2026-12-19") in {
        (row["title"], row["owner_name"], row["due_date"]) for row in all_drafts
    }
    assert client.get(API + "/action-items").json()["items"] == []
