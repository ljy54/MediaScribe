"""Stage B acceptance tests for pre-translation topic summary, candidate term
grounding & conflict detection, durable REVIEWING pause/resume, team glossary
priority, idempotent confirmation, degraded fallback, on-demand retranslation,
workspace RBAC/audit, and Alembic 0009 migration reversibility.
"""

from __future__ import annotations

import json
import uuid
import wave
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import (
    GlossaryTerm,
    Job,
    JobStatus,
    JobType,
    MediaAsset,
    TerminologyDraft,
    TranscriptSegment,
    Translation,
)
from app.db.session import get_engine, write_session
from app.db.teams import AuditLog
from app.main import app
from app.pipeline import jobs as pipeline
from app.pipeline.translator import compute_source_fingerprint
from app.providers.asr import ChunkTranscription
from app.providers.llm import LLMError
from app.services import glossaries as glossary_service
from app.services import jobs as job_service
from app.services import translations as translation_service
from app.services.job_state import JobError
from app.services.queue import queue
from fastapi.testclient import TestClient
from sqlmodel import Session, select

ROOT = Path(__file__).resolve().parents[1]
API = "/api/v1"
PASSWORD = "stage-b-test-password"


@pytest.fixture
def stage_b_env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "stage_b.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(settings, "kb_embedding_base_url", None)
    monkeypatch.setattr(settings, "segment_llm_enabled", False)
    get_engine.cache_clear()
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    try:
        yield tmp_path
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def _register_workspace_actor(
    client: TestClient, email: str, name: str
) -> tuple[dict, str]:
    prof = client.post(
        f"{API}/auth/register",
        json={"email": email, "display_name": name, "password": PASSWORD},
    )
    assert prof.status_code in (200, 201), prof.text
    data = prof.json()
    team_id = data["teams"][0]["id"]
    client.headers["X-Team-ID"] = team_id
    return data, team_id


def test_topic_chunking_candidate_grounding_and_conflict_detection(
    stage_b_env, monkeypatch
):
    monkeypatch.setattr(settings, "topic_chunk_max_segments", 2)

    owner = TestClient(app)
    _, team_id = _register_workspace_actor(owner, "chunk@example.com", "Chunk Owner")

    # Bound team glossary: "大模型" -> "LLM"
    bound_g = owner.post(
        f"{API}/glossaries",
        json={"name": "Core AI Glossary", "source_lang": "zh", "target_lang": "en"},
    ).json()
    owner.post(
        f"{API}/glossaries/{bound_g['id']}/terms",
        json={"source_term": "大模型", "target_term": "LLM", "priority": 120},
    )

    # Secondary workspace glossary (not bound to job): "向量检索" -> "vector retrieval"
    other_g = owner.post(
        f"{API}/glossaries",
        json={"name": "Search Glossary", "source_lang": "zh", "target_lang": "en"},
    ).json()
    owner.post(
        f"{API}/glossaries/{other_g['id']}/terms",
        json={"source_term": "向量检索", "target_term": "vector retrieval"},
    )

    media_path = stage_b_env / "long_video.mp4"
    media_path.write_bytes(b"video")
    with write_session(get_engine()) as db:
        asset = MediaAsset(
            team_id=uuid.UUID(team_id),
            filename="long_video.mp4",
            storage_path=str(media_path),
            size_bytes=5,
            sha256="long-sha",
        )
        db.add(asset)
        db.flush()
        job = Job(
            team_id=uuid.UUID(team_id),
            asset_id=asset.id,
            type=JobType.LOCALIZE,
            language="zh",
            target_langs=["en"],
            glossary_id=uuid.UUID(bound_g["id"]),
            terminology_review=True,
            idempotency_key="chunk-ground-job",
            status=JobStatus.DONE,
            stage=JobStatus.DONE,
            progress=100,
            segment_count=5,
        )
        db.add(job)
        db.flush()
        texts = [
            "本节介绍大模型推理服务与算力集群调度架构。",
            "算力集群在高并发场景下需要动态弹性扩缩容。",
            "知识库模块结合向量检索提升专业问答准确率。",
            "字幕处理管线输出高质量双语字幕文件。",
            "最终系统在算力集群上完成端到端压测验证。",
        ]
        for idx, text in enumerate(texts):
            db.add(
                TranscriptSegment(
                    job_id=job.id,
                    position=idx,
                    start_ms=idx * 3000,
                    end_ms=(idx + 1) * 3000,
                    text=text,
                    lines=[text],
                )
            )
        job_id = str(job.id)

    chunk_calls = {"extract": 0, "merge": 0}

    class ChunkingTopicLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            prompt = messages[0]["content"]
            if "chunk 1 of 3" in prompt:
                chunk_calls["extract"] += 1
                return json.dumps(
                    {
                        "topic_summary": "大模型推理与算力集群调度。",
                        "candidates": [
                            {"source_term": "大模型", "target_term": "large model", "target_lang": "en"},
                            {"source_term": "算力集群", "target_term": "compute cluster", "target_lang": "en"},
                            {"source_term": "幽灵术语", "target_term": "phantom term", "target_lang": "en"},
                        ],
                    }
                )
            if "chunk 2 of 3" in prompt:
                chunk_calls["extract"] += 1
                return json.dumps(
                    {
                        "topic_summary": "向量检索问答与双语字幕。",
                        "candidates": [
                            {"source_term": "向量检索", "target_term": "vector search", "target_lang": "en"},
                            # Untranslated CJK target should be rejected by language sanity check
                            {"source_term": "双语字幕", "target_term": "双语字幕", "target_lang": "en"},
                        ],
                    }
                )
            if "chunk 3 of 3" in prompt:
                chunk_calls["extract"] += 1
                return json.dumps(
                    {
                        "topic_summary": "端到端压测验证。",
                        "candidates": [
                            # Homonym alternative for 算力集群
                            {"source_term": "算力集群", "target_term": "computing cluster", "target_lang": "en"},
                        ],
                    }
                )
            chunk_calls["merge"] += 1
            return json.dumps(
                {
                    "topic_summary": "本视频讲解大模型推理架构、算力集群弹性调度与向量检索实践。"
                }
            )

    monkeypatch.setattr("app.services.terminology.get_llm_provider", ChunkingTopicLLM)

    res = owner.post(f"{API}/jobs/{job_id}/terminology/extract", json={"target_langs": ["en"]})
    assert res.status_code == 200, res.text
    body = res.json()
    assert chunk_calls == {"extract": 3, "merge": 1}
    assert body["chunk_count"] == 3
    assert body["summary_degraded"] is False
    assert "算力集群" in body["topic_summary"]

    by_source = {c["source_term"]: c for c in body["candidates"]}
    # Hallucinated & untranslated same-script candidates were rejected by server grounding
    assert "幽灵术语" not in by_source
    assert "双语字幕" not in by_source

    # Bound team glossary conflict -> auto-skipped with team_priority
    assert by_source["大模型"]["status"] == "SKIPPED"
    assert by_source["大模型"]["conflict"]["kind"] == "team_glossary"
    assert by_source["大模型"]["conflict"]["team_target_term"] == "LLM"
    assert by_source["大模型"]["conflict"]["resolution"] == "team_priority"

    # Cross-workspace glossary conflict surfaced for human review
    assert by_source["向量检索"]["status"] == "APPROVED"
    assert by_source["向量检索"]["conflict"]["kind"] == "workspace_glossary"
    assert by_source["向量检索"]["conflict"]["team_target_term"] == "vector retrieval"

    # Multi-chunk homonym conflict grouped with alternatives & grounded across all 3 occurrences
    cluster_cand = by_source["算力集群"]
    assert cluster_cand["grounded"] is True
    assert len(cluster_cand["segment_ids"]) == 3
    assert cluster_cand["segment_positions"] == [0, 1, 4]
    assert cluster_cand["conflict"]["kind"] == "homonym"
    assert cluster_cand["conflict"]["alternatives"] == ["computing cluster"]


def test_review_pause_restart_timeout_exemption_cancel_and_idempotent_confirm(
    stage_b_env, monkeypatch
):
    class MultiSentenceASR:
        name = "asr-stage-b"

        def transcribe(self, _audio_path, *, language=None, word_timestamps=True):
            return ChunkTranscription(
                text="大模型推理依赖算力集群与延迟优化策略。边缘推理节点与冗余词测试可在本地独立运行。",
                segments=[
                    {
                        "start": 0.0,
                        "end": 3.2,
                        "text": "大模型推理依赖算力集群与延迟优化策略。",
                        "words": [
                            {"start": 0.0, "end": 1.6, "text": "大模型推理依赖算力集群", "probability": 0.98},
                            {"start": 1.6, "end": 3.2, "text": "与延迟优化策略。", "probability": 0.98},
                        ],
                    },
                    {
                        "start": 3.4,
                        "end": 6.6,
                        "text": "边缘推理节点与冗余词测试可在本地独立运行。",
                        "words": [
                            {"start": 3.4, "end": 5.0, "text": "边缘推理节点与冗余词测试", "probability": 0.98},
                            {"start": 5.0, "end": 6.6, "text": "可在本地独立运行。", "probability": 0.98},
                        ],
                    },
                ],
            )

    def fake_extract_audio(_source, out_path):
        frames = 7 * job_service.SAMPLE_RATE
        with wave.open(str(out_path), "wb") as wav:
            wav.setparams((1, 2, job_service.SAMPLE_RATE, frames, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * frames)
        return frames

    llm_calls = {"topic": 0, "translate": 0, "prompts": []}

    class StageBPipelineLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            prompt = messages[0]["content"]
            if "CURRENT segment to translate:" in prompt:
                llm_calls["translate"] += 1
                llm_calls["prompts"].append(prompt)
                if "CURRENT segment to translate: 大模型推理依赖算力集群" in prompt:
                    return json.dumps(
                        {
                            "translation": "LLM inference relies on GPU compute cluster and latency tuning."
                        }
                    )
                return json.dumps(
                    {
                        "translation": "Edge inference nodes and test cases run independently."
                    }
                )
            llm_calls["topic"] += 1
            return json.dumps(
                {
                    "topic_summary": "聚焦大模型推理、算力集群架构与边缘推理部署。",
                    "candidates": [
                        {"source_term": "大模型", "target_term": "Foundation Model", "target_lang": "en"},
                        {"source_term": "算力集群", "target_term": "compute cluster", "target_lang": "en"},
                        {"source_term": "延迟优化", "target_term": "latency optimization", "target_lang": "en"},
                        {"source_term": "冗余词", "target_term": "redundant term", "target_lang": "en"},
                    ],
                }
            )

    monkeypatch.setattr(
        pipeline, "probe_media", lambda _: {"kind": "video", "audio_streams": 1}
    )
    monkeypatch.setattr(pipeline, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(pipeline, "get_asr_provider", MultiSentenceASR)
    monkeypatch.setattr(pipeline, "get_llm_provider", StageBPipelineLLM)

    published_job_ids: list[uuid.UUID] = []
    orig_publish = queue.publish

    def spy_publish(jid: uuid.UUID) -> None:
        published_job_ids.append(jid)
        orig_publish(jid)

    monkeypatch.setattr(queue, "publish", spy_publish)

    owner = TestClient(app)
    owner_prof, _team_id = _register_workspace_actor(
        owner, "editor@example.com", "Lead Reviewer"
    )

    glossary = owner.post(
        f"{API}/glossaries",
        json={"name": "Team Priority Glossary", "source_lang": "zh", "target_lang": "en"},
    ).json()
    gid = glossary["id"]
    owner.post(
        f"{API}/glossaries/{gid}/terms",
        json={"source_term": "大模型", "target_term": "LLM", "priority": 100},
    )

    asset = owner.post(
        f"{API}/assets",
        files={"file": ("lecture.mp4", b"video-fixture", "video/mp4")},
    ).json()
    create_res = owner.post(
        f"{API}/jobs",
        json={
            "asset_id": asset["id"],
            "type": "LOCALIZE",
            "language": "zh",
            "target_langs": ["en"],
            "glossary_id": gid,
            "terminology_review": True,
        },
    )
    assert create_res.status_code == 202, create_res.text
    job_id = create_res.json()["id"]
    job_uuid = uuid.UUID(job_id)
    assert create_res.json()["terminology_review"] is True

    # 1. Worker runs until TRANSLATING and pauses in REVIEWING, releasing lease.
    lease = job_service.claim(job_uuid)
    assert lease is not None
    pipeline.run_job(lease)

    assert llm_calls["topic"] == 1
    assert llm_calls["translate"] == 0

    with Session(get_engine()) as db:
        paused_job = db.get(Job, job_uuid)
        assert paused_job.status == JobStatus.REVIEWING
        assert paused_job.stage == JobStatus.TRANSLATING
        assert paused_job.lease_token is None
        assert paused_job.lease_expires_at is None
        assert paused_job.attempt_deadline is None

    # 2. Runtime timeout sweeper MUST NOT expire or fail REVIEWING jobs.
    job_service.recover_expired()
    assert owner.get(f"{API}/jobs/{job_id}").json()["status"] == "REVIEWING"

    # 3. Survives simulated Worker / API process restart (engine cache reset).
    get_engine().dispose()
    get_engine.cache_clear()
    detail_after_restart = owner.get(f"{API}/jobs/{job_id}").json()
    assert detail_after_restart["status"] == "REVIEWING"
    assert detail_after_restart["terminology_summary"]["state"] == "PENDING"
    assert detail_after_restart["terminology_summary"]["version"] == 1

    # 4. Supports cancellation while REVIEWING, and retry re-enters REVIEWING without re-calling LLM.
    cancel_res = owner.post(f"{API}/jobs/{job_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "CANCELED"

    retry_res = owner.post(f"{API}/jobs/{job_id}/retry")
    assert retry_res.status_code == 202
    assert retry_res.json()["status"] == "QUEUED"

    pipeline.run_job(job_service.claim(job_uuid))
    assert owner.get(f"{API}/jobs/{job_id}").json()["status"] == "REVIEWING"
    assert llm_calls["topic"] == 1  # Reused persisted PENDING draft!

    # 5. Draft editing: modify, skip, remove, add custom term + conflict & version validation.
    term_data = owner.get(f"{API}/jobs/{job_id}/terminology").json()
    assert term_data["version"] == 1

    # Duplicate approved homonym conflict -> 409 ERR_TERMINOLOGY_CONFLICT
    bad_homonym = owner.patch(
        f"{API}/jobs/{job_id}/terminology",
        json={
            "expected_version": 1,
            "candidates": [
                {"source_term": "算力集群", "target_term": "compute cluster", "target_lang": "en", "status": "APPROVED"},
                {"source_term": "算力集群", "target_term": "server farm", "target_lang": "en", "status": "APPROVED"},
            ],
        },
    )
    assert bad_homonym.status_code == 409
    assert bad_homonym.json()["code"] == "ERR_TERMINOLOGY_CONFLICT"

    updated_candidates = []
    for cand in term_data["candidates"]:
        if cand["source_term"] == "算力集群":
            updated_candidates.append({**cand, "target_term": "GPU compute cluster", "status": "APPROVED"})
        elif cand["source_term"] == "延迟优化":
            updated_candidates.append({**cand, "status": "SKIPPED"})
        elif cand["source_term"] == "冗余词":
            updated_candidates.append({**cand, "status": "REMOVED"})
        elif cand["source_term"] == "大模型":
            # Even if editor tries to approve conflicting target, team glossary wins!
            updated_candidates.append({**cand, "target_term": "Big Model", "status": "APPROVED"})
    updated_candidates.append(
        {
            "source_term": "边缘推理",
            "target_term": "edge inference",
            "target_lang": "en",
            "status": "APPROVED",
        }
    )

    patch_res = owner.patch(
        f"{API}/jobs/{job_id}/terminology",
        json={
            "expected_version": 1,
            "topic_summary": "聚焦大模型推理、GPU 算力集群调度与边缘推理部署。",
            "candidates": updated_candidates,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    patched = patch_res.json()
    assert patched["version"] == 2
    patched_by_src = {c["source_term"]: c for c in patched["candidates"]}
    assert "冗余词" not in patched_by_src
    assert patched_by_src["延迟优化"]["status"] == "SKIPPED"
    assert patched_by_src["边缘推理"]["status"] == "APPROVED"
    # Bound team glossary forced conflicting candidate back to SKIPPED
    assert patched_by_src["大模型"]["status"] == "SKIPPED"

    # Editing stale draft v1 -> 409 ERR_VERSION_CONFLICT
    stale_patch = owner.patch(
        f"{API}/jobs/{job_id}/terminology",
        json={"expected_version": 1, "topic_summary": "过期修改"},
    )
    assert stale_patch.status_code == 409
    assert stale_patch.json()["code"] == "ERR_VERSION_CONFLICT"

    # 6. Confirm terminology: freezes snapshot & transitions REVIEWING -> QUEUED once!
    published_before_confirm = len(published_job_ids)
    confirm_res = owner.post(
        f"{API}/jobs/{job_id}/terminology/confirm",
        json={"expected_version": 2},
    )
    assert confirm_res.status_code == 202, confirm_res.text
    confirmed_body = confirm_res.json()
    assert confirmed_body["already_confirmed"] is False
    assert confirmed_body["dispatched"] is True
    assert confirmed_body["job"]["status"] == "QUEUED"
    assert confirmed_body["terminology"]["state"] == "CONFIRMED"
    assert confirmed_body["terminology"]["snapshot_version"] == 1
    assert confirmed_body["terminology"]["confirmed_by"] == owner_prof["id"]
    assert confirmed_body["terminology"]["confirmed_by_name"] == "Lead Reviewer"
    assert confirmed_body["terminology"]["confirmed_at"] is not None
    assert published_job_ids[published_before_confirm:] == [job_uuid]

    # Duplicate confirmation at expected_version=2 is idempotent -> 200, no extra queue publish or audit!
    with Session(get_engine()) as db:
        audit_count_after_first = len(list(db.exec(select(AuditLog))))

    dup_confirm = owner.post(
        f"{API}/jobs/{job_id}/terminology/confirm",
        json={"expected_version": 2},
    )
    assert dup_confirm.status_code == 200
    assert dup_confirm.json()["already_confirmed"] is True
    assert dup_confirm.json()["dispatched"] is False
    assert published_job_ids[published_before_confirm:] == [job_uuid]

    with Session(get_engine()) as db:
        audit_rows = list(db.exec(select(AuditLog)))
        assert len(audit_rows) == audit_count_after_first
        assert sum(1 for a in audit_rows if a.action == "terminology.confirm") == 1

    # Confirming stale version v1 -> 409 ERR_VERSION_CONFLICT
    stale_confirm = owner.post(
        f"{API}/jobs/{job_id}/terminology/confirm",
        json={"expected_version": 1},
    )
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["code"] == "ERR_VERSION_CONFLICT"

    # 7. Worker claims confirmed job and completes translation using frozen snapshot + topic summary!
    updated_term = owner.post(
        f"{API}/glossaries/{gid}/terms",
        json={"source_term": "大模型", "target_term": "Large Language Model"},
    )
    assert updated_term.status_code == 201
    resume_lease = job_service.claim(job_uuid)
    assert resume_lease is not None
    pipeline.run_job(resume_lease)

    final_detail = owner.get(f"{API}/jobs/{job_id}").json()
    assert final_detail["status"] == "DONE"
    assert llm_calls["topic"] == 1
    assert llm_calls["translate"] == 2

    prompt_0, prompt_1 = llm_calls["prompts"]
    assert "GPU 算力集群调度" in prompt_0
    # Team glossary term "LLM" took priority over "Foundation Model" / "Big Model"
    assert '"大模型" -> "LLM"' in prompt_0
    assert "Big Model" not in prompt_0
    assert '"算力集群" -> "GPU compute cluster"' in prompt_0
    # Skipped term "延迟优化" was NOT injected
    assert '"延迟优化"' not in prompt_0
    # Custom approved task term "边缘推理" was injected into segment 2
    assert '"边缘推理" -> "edge inference"' in prompt_1

    # Team glossary table remains strictly untouched by task-scoped candidates!
    team_g_detail = glossary_service.get_glossary(uuid.UUID(gid))
    assert team_g_detail["term_count"] == 1
    assert [t["source_term"] for t in team_g_detail["terms"]] == ["大模型"]

    # Manual translation edit recomputes hits across BOTH team + task snapshot terms!
    tr_list = owner.get(f"{API}/jobs/{job_id}/translations").json()
    assert tr_list["summary"]["expected_terms"] == 3
    assert tr_list["summary"]["hit_terms"] == 3
    first_tr = tr_list["items"][0]
    edited_tr = owner.patch(
        f"{API}/translations/{first_tr['id']}",
        json={
            "translated_text": "LLM inference relies on standard servers.",
            "expected_version": first_tr["version"],
        },
    )
    assert edited_tr.status_code == 200
    # "LLM" matched (1), "GPU compute cluster" violated (1) -> expected 2, hit 1, violation 1
    assert edited_tr.json()["expected_term_count"] == 2
    assert edited_tr.json()["hit_term_count"] == 1
    assert edited_tr.json()["violation_count"] == 1


def test_auto_mode_topic_context_and_degraded_fallback(stage_b_env, monkeypatch):
    class LongASR:
        name = "asr-auto"

        def transcribe(self, _audio_path, *, language=None, word_timestamps=True):
            return ChunkTranscription(
                text="本课程系统讲解分布式存储引擎的日志合并树写入机制与压缩策略。在第二部分我们将对比布隆过滤器在高吞吐随机点查中的内存收益。",
                segments=[
                    {
                        "start": 0.0,
                        "end": 3.5,
                        "text": "本课程系统讲解分布式存储引擎的日志合并树写入机制与压缩策略。",
                        "words": [],
                    },
                    {
                        "start": 3.6,
                        "end": 7.0,
                        "text": "在第二部分我们将对比布隆过滤器在高吞吐随机点查中的内存收益。",
                        "words": [],
                    },
                ],
            )

    def fake_extract_audio(_source, out_path):
        frames = 7 * job_service.SAMPLE_RATE
        with wave.open(str(out_path), "wb") as wav:
            wav.setparams((1, 2, job_service.SAMPLE_RATE, frames, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * frames)
        return frames

    monkeypatch.setattr(
        pipeline, "probe_media", lambda _: {"kind": "video", "audio_streams": 1}
    )
    monkeypatch.setattr(pipeline, "extract_audio", fake_extract_audio)
    monkeypatch.setattr(pipeline, "get_asr_provider", LongASR)

    owner = TestClient(app)
    _, _ = _register_workspace_actor(owner, "auto@example.com", "Auto User")

    # Case A: Auto mode succeeds -> dedicated LLM topic summary generated without pausing
    seen_prompts: list[str] = []

    class AutoSuccessLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            prompt = messages[0]["content"]
            if "CURRENT segment to translate:" in prompt:
                seen_prompts.append(prompt)
                return json.dumps({"translation": "Translated storage engine line."})
            return json.dumps(
                {"topic_summary": "LSM-Tree 分布式存储引擎写入压缩与布隆过滤器点查优化。"}
            )

    monkeypatch.setattr(pipeline, "get_llm_provider", AutoSuccessLLM)
    a1 = owner.post(
        f"{API}/assets",
        files={"file": ("auto_ok.mp4", b"ok-video", "video/mp4")},
    ).json()
    j1 = owner.post(
        f"{API}/jobs",
        json={
            "asset_id": a1["id"],
            "type": "LOCALIZE",
            "language": "zh",
            "target_langs": ["en"],
            "terminology_review": False,
        },
    ).json()
    pipeline.run_job(job_service.claim(uuid.UUID(j1["id"])))

    d1 = owner.get(f"{API}/jobs/{j1['id']}").json()
    assert d1["status"] == "DONE"
    t1 = owner.get(f"{API}/jobs/{j1['id']}/terminology").json()
    assert t1["state"] == "AUTO"
    assert t1["summary_degraded"] is False
    assert "LSM-Tree" in t1["topic_summary"]
    assert any("LSM-Tree" in p for p in seen_prompts)

    # Case B: Topic summary LLM raises LLMError -> falls back to representative source context & records degradation
    degraded_prompts: list[str] = []

    class DegradedTopicLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            prompt = messages[0]["content"]
            if "CURRENT segment to translate:" in prompt:
                degraded_prompts.append(prompt)
                return json.dumps({"translation": "Fallback translated line."})
            raise LLMError("Upstream topic model overloaded", retryable=True)

    monkeypatch.setattr(pipeline, "get_llm_provider", DegradedTopicLLM)
    a2 = owner.post(
        f"{API}/assets",
        files={"file": ("auto_deg.mp4", b"deg-video", "video/mp4")},
    ).json()
    j2 = owner.post(
        f"{API}/jobs",
        json={
            "asset_id": a2["id"],
            "type": "LOCALIZE",
            "language": "zh",
            "target_langs": ["en"],
            "terminology_review": False,
        },
    ).json()
    pipeline.run_job(job_service.claim(uuid.UUID(j2["id"])))

    d2 = owner.get(f"{API}/jobs/{j2['id']}").json()
    assert d2["status"] == "DONE"
    t2 = owner.get(f"{API}/jobs/{j2['id']}/terminology").json()
    assert t2["state"] == "AUTO"
    assert t2["summary_degraded"] is True
    assert "Upstream topic model overloaded" in (t2["degradation_reason"] or "")
    assert "日志合并树" in t2["topic_summary"]
    assert any("日志合并树" in p for p in degraded_prompts)


def test_done_job_on_demand_retranslation_rbac_and_migration_0009(
    stage_b_env, monkeypatch
):
    owner, viewer, outsider = TestClient(app), TestClient(app), TestClient(app)
    _, team_id = _register_workspace_actor(owner, "rbac-owner@example.com", "Owner")
    viewer_prof, _ = _register_workspace_actor(viewer, "rbac-viewer@example.com", "Viewer")
    _register_workspace_actor(outsider, "rbac-out@example.com", "Outsider")

    inv = owner.post(
        f"{API}/teams/{team_id}/invites",
        json={"email": viewer_prof["email"], "role": "VIEWER"},
    ).json()
    viewer.post(f"{API}/teams/accept-invite", json={"token": inv["token"]})
    viewer.headers["X-Team-ID"] = team_id

    media_file = stage_b_env / "done.mp4"
    media_file.write_bytes(b"done-media")
    with write_session(get_engine()) as db:
        asset = MediaAsset(
            team_id=uuid.UUID(team_id),
            filename="done.mp4",
            storage_path=str(media_file),
            size_bytes=10,
            sha256="done-sha",
        )
        db.add(asset)
        db.flush()
        job = Job(
            team_id=uuid.UUID(team_id),
            asset_id=asset.id,
            type=JobType.LOCALIZE,
            language="zh",
            target_langs=["en"],
            glossary_id=None,
            idempotency_key="done-retranslate-job",
            status=JobStatus.DONE,
            stage=JobStatus.DONE,
            progress=100,
            segment_count=2,
        )
        db.add(job)
        db.flush()
        seg0 = TranscriptSegment(
            job_id=job.id,
            position=0,
            start_ms=0,
            end_ms=2500,
            text="欢迎观看系统架构演进分享。",
            lines=["欢迎观看系统架构演进分享。"],
        )
        seg1 = TranscriptSegment(
            job_id=job.id,
            position=1,
            start_ms=2600,
            end_ms=5500,
            text="我们将核心网关拆分为微服务模块。",
            lines=["我们将核心网关拆分为微服务模块。"],
        )
        db.add_all([seg0, seg1])
        db.flush()
        for seg, en_text in [
            (seg0, "Welcome to the system architecture talk."),
            (seg1, "We split the core gateway into small services."),
        ]:
            db.add(
                Translation(
                    job_id=job.id,
                    segment_id=seg.id,
                    target_lang="en",
                    translated_text=en_text,
                    lines=[en_text],
                    model="init",
                    cache_key=f"init-{seg.id}",
                    source_fingerprint=compute_source_fingerprint(seg.text),
                    version=1,
                    status="DONE",
                )
            )
        job_id = str(job.id)
        seg0_id, seg1_id = seg0.id, seg1.id

    # RBAC checks: Viewer can read, forbidden from mutating; Outsider gets 404.
    assert viewer.get(f"{API}/jobs/{job_id}/terminology").status_code == 200
    assert (
        viewer.patch(f"{API}/jobs/{job_id}/terminology", json={"expected_version": 0}).status_code
        == 403
    )
    assert viewer.post(f"{API}/jobs/{job_id}/terminology/extract").status_code == 403
    assert (
        viewer.post(f"{API}/jobs/{job_id}/terminology/confirm", json={"expected_version": 0}).status_code
        == 403
    )
    assert outsider.get(f"{API}/jobs/{job_id}/terminology").status_code == 404
    assert (
        outsider.post(f"{API}/jobs/{job_id}/terminology/confirm", json={"expected_version": 0}).status_code
        == 404
    )

    class OnDemandLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            prompt = messages[0]["content"]
            if "CURRENT segment to translate:" in prompt:
                assert '"微服务" -> "microservice architecture"' in prompt
                return json.dumps(
                    {
                        "translation": "We split the core gateway into microservice architecture modules."
                    }
                )
            return json.dumps(
                {
                    "topic_summary": "核心网关向微服务架构演进。",
                    "candidates": [
                        {
                            "source_term": "微服务",
                            "target_term": "microservice architecture",
                            "target_lang": "en",
                        }
                    ],
                }
            )

    monkeypatch.setattr("app.services.terminology.get_llm_provider", OnDemandLLM)
    monkeypatch.setattr("app.services.translations.get_llm_provider", OnDemandLLM)

    ext = owner.post(f"{API}/jobs/{job_id}/terminology/extract").json()
    assert ext["version"] == 1
    assert len(ext["candidates"]) == 1

    def fail_staging(*args, **kwargs):
        raise JobError("ERR_JOB_STATE", "Simulated scheduling failure")

    with monkeypatch.context() as patch:
        patch.setattr(translation_service, "stage_translation_operation", fail_staging)
        failed_confirm = owner.post(
            f"{API}/jobs/{job_id}/terminology/confirm", json={"expected_version": 1},
        )
    assert failed_confirm.status_code == 409
    assert owner.get(f"{API}/jobs/{job_id}/terminology").json()["version"] == 1
    assert all(row["status"] == "DONE" for row in owner.get(f"{API}/jobs/{job_id}/translations").json()["items"])

    conf = owner.post(
        f"{API}/jobs/{job_id}/terminology/confirm",
        json={"expected_version": 1, "retranslate": True},
    )
    assert conf.status_code == 202, conf.text
    conf_body = conf.json()
    assert len(conf_body["retranslate_jobs"]) == 1
    derived_job_id = conf_body["retranslate_jobs"][0]["id"]
    # Only segment 1 contains "微服务", so only 1 segment was marked STALE and enqueued!
    assert conf_body["retranslate_jobs"][0]["segment_count"] == 1

    trs_mid = owner.get(f"{API}/jobs/{job_id}/translations").json()
    by_seg_mid = {item["segment_id"]: item for item in trs_mid["items"]}
    assert by_seg_mid[seg0_id]["status"] == "DONE"
    assert by_seg_mid[seg1_id]["status"] == "STALE"

    # Execute derived retranslation job in Worker
    pipeline.run_job(job_service.claim(uuid.UUID(derived_job_id)))

    trs_after = owner.get(f"{API}/jobs/{job_id}/translations").json()
    assert trs_after["language_status"]["en"]["export_ready"] is True
    by_seg_after = {item["segment_id"]: item for item in trs_after["items"]}
    assert by_seg_after[seg1_id]["status"] == "DONE"
    assert "microservice architecture" in by_seg_after[seg1_id]["translated_text"]
    assert by_seg_after[seg1_id]["expected_term_count"] == 1
    assert by_seg_after[seg1_id]["hit_term_count"] == 1

    # Verify Alembic 0009 downgrade -> upgrade -> check roundtrip with populated DB
    alembic_cfg = Config(str(ROOT / "alembic.ini"))
    get_engine().dispose()
    get_engine.cache_clear()
    command.downgrade(alembic_cfg, "0008_translation_consistency_and_ops")
    command.upgrade(alembic_cfg, "head")
    command.check(alembic_cfg)

    with Session(get_engine()) as db:
        assert db.exec(select(TerminologyDraft)).all() == []
        assert db.exec(select(GlossaryTerm)).all() == []
