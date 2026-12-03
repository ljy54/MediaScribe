"""Regression and Stage A acceptance tests for translation consistency, snapshots,
async retranslation operations, migration provenance, export validation, and RBAC.
"""

import json
import sqlite3
import uuid
from hashlib import sha256
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import (
    GlossaryHit,
    GlossaryTerm,
    Job,
    JobStatus,
    JobType,
    MediaAsset,
    TranscriptRevision,
    TranscriptSegment,
    Translation,
)
from app.db.session import get_engine, write_session
from app.main import app
from app.pipeline import jobs as pipeline
from app.pipeline.translator import (
    build_translation_cache_key,
    compute_source_fingerprint,
)
from app.services import exports as export_service
from app.services import glossaries as glossary_service
from app.services import jobs as job_service
from app.services import segments as segment_service
from app.services import translations as translation_service
from app.services.job_state import JobError
from fastapi.testclient import TestClient
from sqlmodel import Session, select

ROOT = Path(__file__).resolve().parents[1]
API = "/api/v1"
PASSWORD = "stage-a-test-password"


class EchoLLM:
    def __init__(self):
        self.calls = 0

    def chat(self, messages, *, max_tokens):
        self.calls += 1
        current = messages[0]["content"].split("CURRENT segment to translate: ")[1]
        return json.dumps({"translation": f"EN[{current.splitlines()[0]}]"})


@pytest.fixture
def translated_job(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "review.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(settings, "kb_embedding_base_url", None)
    get_engine.cache_clear()
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")
    try:
        with write_session(get_engine()) as session:
            asset_path = tmp_path / "a.mp4"
            asset_path.write_bytes(b"video-bytes")
            asset = MediaAsset(
                filename="a.mp4",
                storage_path=str(asset_path),
                size_bytes=len(b"video-bytes"),
                sha256="x",
            )
            session.add(asset)
            session.flush()
            job = Job(
                asset_id=asset.id,
                type=JobType.LOCALIZE,
                language="zh",
                target_langs=["en"],
                idempotency_key="review",
                status=JobStatus.DONE,
                stage=JobStatus.DONE,
                progress=100,
                segment_count=3,
            )
            session.add(job)
            session.flush()
            for i, text in enumerate(["第一句。", "第二句。", "第三句。"]):
                session.add(
                    TranscriptSegment(
                        job_id=job.id,
                        position=i,
                        start_ms=i * 3000,
                        end_ms=i * 3000 + 2500,
                        text=text,
                        lines=[text],
                        words=[],
                    )
                )
            job_id = job.id
        translation_service.translate_job(
            job_id, target_lang="en", llm_provider=EchoLLM(), model_name="echo"
        )
        segment_service.save_revision(job_id, note="base")
        yield job_id
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def _translations(job_id):
    with Session(get_engine()) as session:
        return list(
            session.exec(
                select(Translation)
                .where(Translation.job_id == job_id)
                .order_by(Translation.segment_id)
            )
        )


def _segments(job_id):
    with Session(get_engine()) as session:
        return list(
            session.exec(
                select(TranscriptSegment)
                .where(TranscriptSegment.job_id == job_id)
                .order_by(TranscriptSegment.position)
            )
        )


def _first_segment_id(job_id):
    return _segments(job_id)[0].id


def test_undo_keeps_translations_and_bilingual_export(translated_job):
    assert len(_translations(translated_job)) == 3
    segment_service.update_segment(_first_segment_id(translated_job), start_ms=100)
    segment_service.undo_segments(translated_job)

    assert len(_translations(translated_job)) == 3
    export_service.create_export(translated_job, "srt", lang="en", bilingual=True)


def test_source_edit_invalidates_translation(translated_job):
    seg_id = _first_segment_id(translated_job)
    segment_service.update_segment(seg_id, text="完全不同的内容。")

    with Session(get_engine()) as session:
        row = session.exec(
            select(Translation).where(Translation.segment_id == seg_id)
        ).one()
    assert row.status == "STALE"
    assert row.status != "DONE"


def test_edit_split_merge_undo_restore_preview_and_historical_export(
    translated_job, legacy_login
):
    orig_segs = _segments(translated_job)
    orig_ids = [s.id for s in orig_segs]

    # Save a valid v1 export before any edits; it must stay downloadable as historical later.
    saved_export, _ = export_service.create_export(
        translated_job, "srt", lang="en", bilingual=True
    )

    # 1. Pure time adjustment keeps translation DONE and re-evaluates QA overflow.
    segment_service.update_segment(orig_ids[0], start_ms=200, end_ms=600)
    tr_info = translation_service.list_job_translations(translated_job, target_lang="en")
    assert tr_info["language_status"]["en"]["export_ready"] is True
    first_tr = next(i for i in tr_info["items"] if i["segment_id"] == orig_ids[0])
    assert first_tr["status"] == "DONE"
    assert "DURATION_OVERFLOW" in first_tr["qa_issues"]

    # 2. Source text edit marks segment STALE, blocks formal export, shows marker in preview.
    segment_service.update_segment(orig_ids[0], text="修改后的第一句。")
    with pytest.raises(JobError) as exc_info:
        export_service.create_export(translated_job, "srt", lang="en", bilingual=True)
    assert exc_info.value.code == "ERR_TRANSLATION_INCOMPLETE"
    assert "已过期" in str(exc_info.value)

    with TestClient(app) as client:
        legacy_login(client)
        formal_dl = client.get(
            f"{API}/jobs/{translated_job}/exports/srt?lang=en&bilingual=true"
        )
        assert formal_dl.status_code == 409
        assert formal_dl.json()["code"] == "ERR_TRANSLATION_INCOMPLETE"

        preview_vtt = client.get(
            f"{API}/jobs/{translated_job}/exports/vtt?lang=en&bilingual=true&inline=true"
        )
        assert preview_vtt.status_code == 200
        assert "[译文已过期]" in preview_vtt.text

        # Historical export remains downloadable with original valid content.
        exp_list = client.get(f"{API}/jobs/{translated_job}/exports").json()["items"]
        assert exp_list[0]["id"] == saved_export["id"]
        assert exp_list[0]["is_historical"] is True
        hist_dl = client.get(f"{API}/exports/{saved_export['id']}/download")
        assert hist_dl.status_code == 200
        assert "EN[第一句。]" in hist_dl.text

    # Undo text edit -> restores "第一句。" and its DONE translation while keeping untouched IDs!
    segment_service.undo_segments(translated_job)
    after_undo_segs = _segments(translated_job)
    assert [s.id for s in after_undo_segs] == orig_ids
    assert export_service.create_export(
        translated_job, "vtt", lang="en", bilingual=True
    )[0]["format"] == "vtt"

    # 3. Split invalidates left segment (STALE) and leaves right segment MISSING; undo restores!
    split_res = segment_service.split_segment(orig_ids[1], char_offset=2)
    assert len(split_res["retranslate_segment_ids"]) == 2
    st_after_split = translation_service.list_job_translations(
        translated_job, target_lang="en"
    )["language_status"]["en"]
    assert st_after_split["export_ready"] is False
    assert st_after_split["stale"] == 1
    assert st_after_split["missing"] == 1

    preview_bytes, _, _ = export_service.render_download(
        translated_job,
        "srt",
        include_speakers=False,
        font_size=None,
        lang="en",
        bilingual=True,
        inline=True,
    )
    preview_str = preview_bytes.decode("utf-8")
    assert "[译文已过期]" in preview_str
    assert "[缺失译文]" in preview_str

    segment_service.undo_segments(translated_job)
    assert len(_segments(translated_job)) == 3
    assert translation_service.list_job_translations(translated_job, target_lang="en")[
        "language_status"
    ]["en"]["export_ready"] is True

    # 4. Merge invalidates merged segment and cascades deleted segment; undo restores BOTH translations!
    saved_before_merge = segment_service.save_revision(translated_job, note="pre-merge")
    merge_res = segment_service.merge_segments(translated_job, [orig_ids[1], orig_ids[2]])
    assert len(_segments(translated_job)) == 2
    assert len(merge_res["retranslate_segment_ids"]) == 1
    with pytest.raises(JobError) as merge_exp_err:
        export_service.create_export(translated_job, "srt", lang="en", bilingual=True)
    assert merge_exp_err.value.code == "ERR_TRANSLATION_INCOMPLETE"

    # Restore saved pre-merge version -> all 3 segments and all 3 DONE translations restored!
    segment_service.restore_revision(translated_job, saved_before_merge["version"])
    restored_trs = _translations(translated_job)
    assert len(restored_trs) == 3
    assert [t.translated_text for t in restored_trs] == [
        "EN[第一句。]",
        "EN[第二句。]",
        "EN[第三句。]",
    ]
    assert export_service.create_export(
        translated_job, "ass", lang="en", bilingual=True
    )[0]["format"] == "ass"


def test_legacy_snapshot_unique_exact_match_and_unverified_fallback(
    translated_job, legacy_login
):
    segs = _segments(translated_job)
    # Inject a legacy v1 snapshot (no format_version, no stable_id, no translations):
    # - Segment 0 matches uniquely on (start_ms, end_ms, text, speaker_label) -> stays DONE
    # - Segment 1 has shifted start_ms (non-exact match, same text) -> becomes UNVERIFIED
    # - Segment 2 has completely new text -> becomes MISSING
    legacy_snapshot = {
        "speakers": [],
        "segments": [
            {
                "position": 0,
                "start_ms": segs[0].start_ms,
                "end_ms": segs[0].end_ms,
                "text": segs[0].text,
                "lines": [segs[0].text],
                "words": [],
                "speaker_label": None,
                "timing_overflow": False,
            },
            {
                "position": 1,
                "start_ms": segs[1].start_ms + 150,
                "end_ms": segs[1].end_ms,
                "text": segs[1].text,
                "lines": [segs[1].text],
                "words": [],
                "speaker_label": None,
                "timing_overflow": False,
            },
            {
                "position": 2,
                "start_ms": segs[2].start_ms,
                "end_ms": segs[2].end_ms,
                "text": "旧快照中的新句子。",
                "lines": ["旧快照中的新句子。"],
                "words": [],
                "speaker_label": None,
                "timing_overflow": False,
            },
        ],
    }
    with write_session(get_engine()) as session:
        latest = segment_service.latest_revision(session, translated_job)
        legacy_ver = (latest.version + 1) if latest else 10
        session.add(
            TranscriptRevision(
                job_id=translated_job,
                version=legacy_ver,
                parent_version=latest.version if latest else None,
                source="legacy_test",
                snapshot=legacy_snapshot,
            )
        )

    segment_service.restore_revision(translated_job, legacy_ver)
    after_segs = _segments(translated_job)
    assert after_segs[0].id == segs[0].id  # Uniquely matched segment preserved ID!

    tr_state = translation_service.list_job_translations(translated_job, target_lang="en")
    lang_st = tr_state["language_status"]["en"]
    assert lang_st["valid"] == 1
    assert lang_st["unverified"] == 1
    assert lang_st["missing"] == 1
    assert lang_st["export_ready"] is False

    # Preview explicitly shows [待核验] and [缺失译文], while formal export blocks.
    preview_bytes, _, _ = export_service.render_download(
        translated_job,
        "vtt",
        include_speakers=False,
        font_size=None,
        lang="en",
        bilingual=True,
        inline=True,
    )
    text_vtt = preview_bytes.decode("utf-8")
    assert "EN[第一句。]" in text_vtt
    assert "[待核验] EN[第二句。]" in text_vtt
    assert "[缺失译文]" in text_vtt

    with pytest.raises(JobError) as err:
        export_service.create_export(translated_job, "srt", lang="en", bilingual=True)
    assert err.value.code == "ERR_TRANSLATION_INCOMPLETE"
    assert "待核验" in str(err.value) and "缺失" in str(err.value)

    # Confirming the UNVERIFIED translation via PATCH marks it DONE with source_fingerprint.
    unverified_item = next(
        i for i in tr_state["items"] if i["status"] == "UNVERIFIED"
    )
    confirmed = translation_service.update_translation_text(
        unverified_item["id"], translated_text=unverified_item["translated_text"]
    )
    assert confirmed["status"] == "DONE"
    assert confirmed["source_fingerprint"] == compute_source_fingerprint(after_segs[1].text)


def test_manual_translation_edit_recomputes_glossary_hits_and_frozen_version(
    translated_job,
):
    g = glossary_service.create_glossary(
        name="Review Glossary", source_lang="zh", target_lang="en"
    )
    gid = uuid.UUID(g["id"])
    glossary_service.add_or_upsert_term(
        gid, source_term="第一句", target_term="First Clause"
    )

    class TermCompliantLLM:
        def chat(self, messages, *, max_tokens):
            prompt = messages[0]["content"]
            if "第一句" in prompt:
                return json.dumps({"translation": "This is the First Clause."})
            return json.dumps({"translation": "Other translated line."})

    translation_service.translate_job(
        translated_job,
        target_lang="en",
        glossary_id=gid,
        force=True,
        llm_provider=TermCompliantLLM(),
        model_name="term-llm",
    )
    first_seg_id = _first_segment_id(translated_job)
    tr_before = next(
        t for t in _translations(translated_job) if t.segment_id == first_seg_id
    )
    assert tr_before.glossary_version == 2
    assert tr_before.hit_term_count == 1 and tr_before.violation_count == 0

    # 1. Manual edit removing mandatory term updates hit_term_count, violation_count, and GlossaryHit.
    updated_bad = translation_service.update_translation_text(
        tr_before.id, translated_text="This is the opening sentence."
    )
    assert updated_bad["hit_term_count"] == 0
    assert updated_bad["violation_count"] == 1
    assert glossary_service.translation_and_glossary_metrics()[
        "glossary_consistency_rate"
    ] == 0.0

    # 2. Bump glossary to v3 with a different target term WITHOUT retranslating the job.
    # Manual edit on the existing v2 translation must evaluate against v2's frozen term ("First Clause").
    glossary_service.add_or_upsert_term(
        gid, source_term="第一句", target_term="Opening Statement"
    )
    updated_v2_fixed = translation_service.update_translation_text(
        tr_before.id, translated_text="Restored First Clause manually."
    )
    assert updated_v2_fixed["glossary_version"] == 2
    assert updated_v2_fixed["hit_term_count"] == 1
    assert updated_v2_fixed["violation_count"] == 0
    with Session(get_engine()) as session:
        hit = session.exec(
            select(GlossaryHit).where(GlossaryHit.segment_id == first_seg_id)
        ).one()
        assert hit.matched is True and hit.expected_target == "First Clause"


def test_async_retranslate_concurrency_lease_preemption_cache_and_isolation(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "db_path", tmp_path / "async_ops.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "frontend_origin", "http://localhost:5173")
    monkeypatch.setattr(settings, "kb_embedding_base_url", None)
    get_engine.cache_clear()
    command.upgrade(Config(str(ROOT / "alembic.ini")), "head")

    try:
        owner, viewer, outsider = TestClient(app), TestClient(app), TestClient(app)
        owner_prof = owner.post(
            API + "/auth/register",
            json={"email": "owner@example.com", "display_name": "owner", "password": PASSWORD},
        ).json()
        viewer_prof = viewer.post(
            API + "/auth/register",
            json={"email": "viewer@example.com", "display_name": "viewer", "password": PASSWORD},
        ).json()
        outsider.post(
            API + "/auth/register",
            json={"email": "out@example.com", "display_name": "out", "password": PASSWORD},
        )
        team_id = owner_prof["teams"][0]["id"]
        owner.headers["X-Team-ID"] = team_id

        inv = owner.post(
            f"{API}/teams/{team_id}/invites",
            json={"email": viewer_prof["email"], "role": "VIEWER"},
        ).json()
        viewer.post(API + "/teams/accept-invite", json={"token": inv["token"]})
        viewer.headers["X-Team-ID"] = team_id

        with write_session(get_engine()) as db:
            media_file = tmp_path / "demo.mp4"
            media_file.write_bytes(b"demo")
            asset = MediaAsset(
                team_id=uuid.UUID(team_id),
                filename="demo.mp4",
                storage_path=str(media_file),
                size_bytes=4,
                sha256="demo-sha",
            )
            db.add(asset)
            db.flush()
            job = Job(
                team_id=uuid.UUID(team_id),
                asset_id=asset.id,
                type=JobType.LOCALIZE,
                language="zh",
                target_langs=[],
                idempotency_key="src-job-1",
                status=JobStatus.DONE,
                stage=JobStatus.DONE,
                progress=100,
                segment_count=2,
                audio_frames=160_000,
            )
            db.add(job)
            db.flush()
            s0 = TranscriptSegment(
                job_id=job.id, position=0, start_ms=0, end_ms=2000, text="首句内容。", lines=["首句内容。"]
            )
            s1 = TranscriptSegment(
                job_id=job.id, position=1, start_ms=2200, end_ms=4500, text="次句内容。", lines=["次句内容。"]
            )
            db.add_all([s0, s1])
            db.flush()
            segment_service.record_revision(db, job, source="segmenter")
            job_id = job.id
            seg_ids = [s0.id, s1.id]

        # 1. RBAC & cross-team checks on new endpoint
        assert (
            outsider.post(
                f"{API}/jobs/{job_id}/translation-operations",
                json={"target_lang": "en"},
            ).status_code
            == 404
        )
        assert (
            viewer.post(
                f"{API}/jobs/{job_id}/translation-operations",
                json={"target_lang": "en"},
            ).status_code
            == 403
        )
        # Wrong expected_version rejected with 409
        bad_ver = owner.post(
            f"{API}/jobs/{job_id}/translation-operations",
            json={"target_lang": "en", "expected_version": 99},
        )
        assert bad_ver.status_code == 409
        assert bad_ver.json()["code"] == "ERR_VERSION_CONFLICT"

        # 2. Submit async full translation & check idempotency deduplication
        sub1 = owner.post(
            f"{API}/jobs/{job_id}/translation-operations",
            json={"target_lang": "en", "expected_version": 1},
        )
        assert sub1.status_code == 202
        op1_id = sub1.json()["id"]
        sub1_dup = owner.post(
            f"{API}/jobs/{job_id}/translation-operations",
            json={"target_lang": "en", "expected_version": 1},
        )
        assert sub1_dup.status_code == 202
        assert sub1_dup.json()["id"] == op1_id

        # Viewer can inspect derived job status, outsider gets 404
        assert viewer.get(f"{API}/jobs/{op1_id}").status_code == 200
        assert outsider.get(f"{API}/jobs/{op1_id}").status_code == 404
        assert viewer.post(f"{API}/jobs/{op1_id}/cancel").status_code == 403

        echo = EchoLLM()
        monkeypatch.setattr("app.services.translations.get_llm_provider", lambda: echo)
        pipeline.run_job(job_service.claim(uuid.UUID(op1_id)))

        assert owner.get(f"{API}/jobs/{op1_id}").json()["status"] == "DONE"
        assert echo.calls == 2

        # Derived job is shown in source job's derived_jobs, NOT in primary /jobs, KB, or Dashboard jobs.total!
        src_detail = owner.get(f"{API}/jobs/{job_id}").json()
        assert [d["id"] for d in src_detail["derived_jobs"]] == [op1_id]
        assert [j["id"] for j in owner.get(f"{API}/jobs").json()["items"]] == [str(job_id)]
        assert owner.get(f"{API}/kb/status").json()["eligible_sources"] == 1
        assert owner.get(f"{API}/dashboard/summary").json()["jobs"]["total"] == 1

        # Viewer can download valid formal bilingual export now.
        assert (
            viewer.get(f"{API}/jobs/{job_id}/exports/srt?lang=en&bilingual=true").status_code
            == 200
        )

        # 3. Concurrent edit during Worker execution discards stale LLM output!
        owner.patch(f"{API}/segments/{seg_ids[0]}", json={"text": "首句第一次改。"})
        # Viewer blocked from formal export while seg 0 is STALE
        assert (
            viewer.get(f"{API}/jobs/{job_id}/exports/srt?lang=en&bilingual=true").status_code
            == 409
        )

        sub_seg = owner.post(
            f"{API}/jobs/{job_id}/translation-operations",
            json={"target_lang": "en", "segment_ids": [seg_ids[0]], "expected_version": 2},
        )
        assert sub_seg.status_code == 202
        op_conflict_id = uuid.UUID(sub_seg.json()["id"])

        class ConcurrentMutatingLLM:
            def chat(self, messages, *, max_tokens):
                # Simulate user editing segment 0 while Worker is awaiting LLM response!
                segment_service.update_segment(
                    seg_ids[0], text="首句并发再改。", team_id=uuid.UUID(team_id)
                )
                return json.dumps({"translation": "STALE_RESULT_FOR_FIRST_EDIT"})

        monkeypatch.setattr(
            "app.services.translations.get_llm_provider", ConcurrentMutatingLLM
        )
        pipeline.run_job(job_service.claim(op_conflict_id))

        conflict_detail = owner.get(f"{API}/jobs/{op_conflict_id}").json()
        assert conflict_detail["status"] == "FAILED"
        assert conflict_detail["error_code"] == "ERR_TRANSLATION_CONFLICT"
        # Stale LLM result MUST NOT have been written to translations!
        trs_after_conflict = _translations(job_id)
        seg0_tr = next(t for t in trs_after_conflict if t.segment_id == seg_ids[0])
        assert "STALE_RESULT_FOR_FIRST_EDIT" not in seg0_tr.translated_text
        assert seg0_tr.status == "STALE"

        # 4. Lease preemption (LeaseLost) prevents stale worker from writing!
        sub_lease = owner.post(
            f"{API}/jobs/{job_id}/translation-operations",
            json={"target_lang": "en", "segment_ids": [seg_ids[0]], "expected_version": 3},
        )
        op_lease_id = uuid.UUID(sub_lease.json()["id"])
        stale_lease = job_service.claim(op_lease_id)
        assert stale_lease is not None

        class LeaseExpiringLLM:
            def chat(self, messages, *, max_tokens):
                # Preempt lease via cancel while LLM is in-flight!
                job_service.cancel(op_lease_id)
                return json.dumps({"translation": "PREEMPTED_WORKER_RESULT"})

        monkeypatch.setattr("app.services.translations.get_llm_provider", LeaseExpiringLLM)
        pipeline.run_job(stale_lease)
        seg0_tr_after_preempt = next(
            t for t in _translations(job_id) if t.segment_id == seg_ids[0]
        )
        assert "PREEMPTED_WORKER_RESULT" not in seg0_tr_after_preempt.translated_text
        assert seg0_tr_after_preempt.status == "STALE"

        # 5. Cache key differentiates workspace, source, lang, model, glossary snapshot, context, prompt_version.
        t_a = GlossaryTerm(
            id=1, glossary_id=uuid.uuid4(), source_term="术语", normalized_source="术语", target_term="TermA"
        )
        t_b = GlossaryTerm(
            id=1, glossary_id=t_a.glossary_id, source_term="术语", normalized_source="术语", target_term="TermB"
        )
        base_kwargs = {
            "source_text": "包含术语的句子。",
            "target_lang": "en",
            "model_name": "m1",
            "glossary_id": str(t_a.glossary_id),
            "glossary_version": 1,
            "cache_namespace": "team-1",
            "glossary_terms": [t_a],
            "prev_text": "上文A",
            "next_text": "下文A",
            "summary_context": "摘要A",
            "prompt_version": "v2",
        }
        k_base = build_translation_cache_key(**base_kwargs)
        assert build_translation_cache_key(**{**base_kwargs, "cache_namespace": "team-2"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "source_text": "另一句。"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "target_lang": "ja"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "model_name": "m2"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "glossary_terms": [t_b]}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "prev_text": "上文B"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "summary_context": "摘要B"}) != k_base
        assert build_translation_cache_key(**{**base_kwargs, "prompt_version": "v3"}) != k_base
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def test_alembic_0008_empty_existing_translations_and_legacy_snapshots(
    tmp_path, monkeypatch
):
    config = Config(str(ROOT / "alembic.ini"))

    # Case 1: Empty database upgrade + check
    monkeypatch.setattr(settings, "db_path", tmp_path / "empty.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    get_engine.cache_clear()
    try:
        command.upgrade(config, "head")
        command.check(config)
    finally:
        get_engine().dispose()
        get_engine.cache_clear()

    # Case 2 & 3: Existing translations (valid provenance vs edited/unverified) + legacy v1 snapshots
    monkeypatch.setattr(settings, "db_path", tmp_path / "populated.sqlite3")
    get_engine.cache_clear()
    try:
        command.upgrade(config, "0007_job_traces")
        conn = sqlite3.connect(settings.db_path)
        team_hex = "00000000000000000000000000000001"
        team_str = str(uuid.UUID(team_hex))
        aid = uuid.uuid4().hex
        jid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO media_assets (id,team_id,filename,storage_path,size_bytes,sha256,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,1,1)",
            (aid, team_hex, "old.mp4", str(tmp_path / "old.mp4"), 10, "sha"),
        )
        conn.execute(
            "INSERT INTO jobs (id,team_id,asset_id,type,language,target_langs,idempotency_key,status,stage,"
            "progress,revision,attempts,created_at,updated_at,audio_frames,next_frame,segment_count) "
            "VALUES (?,?,?,?,?,'[\"en\"]',?,?,?,100,1,1,1,1,0,0,2)",
            (jid, team_hex, aid, "LOCALIZE", "zh", "mig-08-key", "DONE", "DONE"),
        )
        conn.execute(
            "INSERT INTO transcript_segments (id,job_id,position,start_ms,end_ms,text,words,lines,timing_overflow) "
            "VALUES (101,?,0,0,2000,'原文未改动。','[]','[\"原文未改动。\"]',0)",
            (jid,),
        )
        conn.execute(
            "INSERT INTO transcript_segments (id,job_id,position,start_ms,end_ms,text,words,lines,timing_overflow) "
            "VALUES (102,?,1,2100,4000,'迁移前已被改过的原文。','[]','[\"迁移前已被改过的原文。\"]',0)",
            (jid,),
        )
        # Translation 101 has a genuine pre-0008 6-part cache_key matching '原文未改动。'
        valid_ck = sha256(
            f"原文未改动。\x00en\x00qwen\x00none\x000\x00{team_str}".encode()
        ).hexdigest()
        # Translation 102 had cache_key for '旧原文。' while segment 102 now says '迁移前已被改过的原文。'
        stale_ck = sha256(
            f"旧原文。\x00en\x00qwen\x00none\x000\x00{team_str}".encode()
        ).hexdigest()
        conn.execute(
            "INSERT INTO translations (id,job_id,segment_id,target_lang,translated_text,lines,model,"
            "glossary_version,cache_key,expected_term_count,hit_term_count,violation_count,status,created_at,updated_at) "
            "VALUES (201,?,101,'en','Unchanged source translation.','[\"Unchanged source translation.\"]','qwen',0,?,0,0,0,'DONE',1,1)",
            (jid, valid_ck),
        )
        conn.execute(
            "INSERT INTO translations (id,job_id,segment_id,target_lang,translated_text,lines,model,"
            "glossary_version,cache_key,expected_term_count,hit_term_count,violation_count,status,created_at,updated_at) "
            "VALUES (202,?,102,'en','Old unverified translation.','[\"Old unverified translation.\"]','qwen',0,?,0,0,0,'DONE',1,1)",
            (jid, stale_ck),
        )
        legacy_snap = json.dumps(
            {
                "speakers": [],
                "segments": [
                    {
                        "position": 0,
                        "start_ms": 0,
                        "end_ms": 2000,
                        "text": "原文未改动。",
                        "lines": ["原文未改动。"],
                        "words": [],
                        "speaker_label": None,
                        "timing_overflow": False,
                    },
                    {
                        "position": 1,
                        "start_ms": 2100,
                        "end_ms": 4000,
                        "text": "迁移前已被改过的原文。",
                        "lines": ["迁移前已被改过的原文。"],
                        "words": [],
                        "speaker_label": None,
                        "timing_overflow": False,
                    },
                ],
            },
            ensure_ascii=False,
        )
        conn.execute(
            "INSERT INTO transcript_revisions (job_id,version,parent_version,source,snapshot,created_at) "
            "VALUES (?,1,NULL,'segmenter',?,1)",
            (jid, legacy_snap),
        )
        conn.commit()
        conn.close()

        command.upgrade(config, "head")
        command.check(config)

        job_uuid = uuid.UUID(jid)
        segs_after = _segments(job_uuid)
        assert all(len(s.stable_id) == 32 for s in segs_after)

        trs_after = {t.id: t for t in _translations(job_uuid)}
        assert trs_after[201].status == "DONE"
        assert trs_after[201].source_fingerprint == compute_source_fingerprint("原文未改动。")
        assert trs_after[202].status == "UNVERIFIED"
        assert trs_after[202].source_fingerprint is None

        # Verify KB triggers from 0006 survived 0008 DDL without being dropped!
        with Session(get_engine()) as session:
            triggers = {
                row[0]
                for row in session.connection().exec_driver_sql(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                )
            }
        assert {
            "kb_segments_insert",
            "kb_segments_update",
            "kb_segments_delete",
            "kb_jobs_update",
            "jobs_delete_derived",
        }.issubset(triggers)

        # Verify restoring the pre-migration legacy v1 snapshot works cleanly
        segment_service.restore_revision(job_uuid, 1)
        trs_restored = {t.id: t for t in _translations(job_uuid)}
        assert trs_restored[201].status == "DONE"
        assert trs_restored[202].status == "UNVERIFIED"

        # Downgrade to 0007 and re-upgrade to head
        command.downgrade(config, "0007_job_traces")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        get_engine().dispose()
        get_engine.cache_clear()
