import json
import sqlite3
import uuid
import wave
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import GlossaryTerm, JobStatus, SubtitleFile
from app.db.session import get_engine
from app.main import app
from app.pipeline import jobs as pipeline
from app.pipeline.translator import translate_segment_with_context
from app.providers.asr import ChunkTranscription
from app.services import glossaries as glossary_service
from app.services import jobs
from fastapi.testclient import TestClient
from sqlmodel import Session, select

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "p3.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "diarization_enabled", False)
    monkeypatch.setattr(settings, "asr_window_seconds", 10)
    get_engine.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, "head")
    try:
        yield config
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def test_glossary_normalization_priority_and_boundaries():
    assert glossary_service.normalize_term("　ＡＰＩ　网关 ") == "api 网关"
    assert glossary_service.normalize_term("ＭｅｄｉａＳｃｒｉｂｅ", case_sensitive=True) == "MediaScribe"

    t_broad = GlossaryTerm(
        id=1,
        glossary_id=uuid.uuid4(),
        source_term="MediaScribe",
        normalized_source="mediascribe",
        target_term="MediaScribe",
        priority=100,
    )
    t_specific = GlossaryTerm(
        id=2,
        glossary_id=t_broad.glossary_id,
        source_term="MediaScribe Studio",
        normalized_source="mediascribe studio",
        target_term="MediaScribe 工作台",
        priority=200,
    )
    t_api = GlossaryTerm(
        id=3,
        glossary_id=t_broad.glossary_id,
        source_term="API",
        normalized_source="api",
        target_term="接口",
        priority=150,
    )

    matched = glossary_service.match_glossary_terms(
        "Use ＭｅｄｉａＳｃｒｉｂｅ　Ｓｔｕｄｉｏ in the capital city via api.",
        [t_broad, t_specific, t_api],
    )
    # "MediaScribe Studio" suppresses overlapping "MediaScribe"; "api" matches while "capital" does not.
    assert [m.source_term for m in matched] == ["MediaScribe Studio", "API"]

    hits, violations, _ = glossary_service.verify_glossary_hits(
        matched, "在首都通过接口使用 MediaScribe 工作台。"
    )
    assert hits == 2 and violations == 0


def test_glossary_crud_and_csv_xlsx_import_export(database, legacy_login):
    with TestClient(app) as client:
        legacy_login(client)
        created = client.post(
            "/api/v1/glossaries",
            json={"name": "Tech Glossary", "source_lang": "zh", "target_lang": "en"},
        )
        assert created.status_code == 201
        gid = created.json()["id"]
        assert created.json()["version"] == 1

        upserted = client.post(
            f"/api/v1/glossaries/{gid}/terms",
            json={
                "source_term": "说话人分离",
                "target_term": "speaker diarization",
                "priority": 200,
                "notes": "Core ASR term",
            },
        )
        assert upserted.status_code == 201
        assert upserted.json()["glossary_version"] == 2

        # CSV import (updates existing + creates new)
        csv_body = (
            "source_term,target_term,priority,case_sensitive,notes\n"
            "说话人分离,speaker diarization,250,false,Updated priority\n"
            "术语库,glossary,180,false,\n"
        ).encode()
        imp_csv = client.post(
            f"/api/v1/glossaries/{gid}/terms/import",
            files={"file": ("terms.csv", csv_body, "text/csv")},
        )
        assert imp_csv.status_code == 200
        assert imp_csv.json()["created"] == 1
        assert imp_csv.json()["updated"] == 1
        assert imp_csv.json()["version"] == 3

        # Export XLSX, then re-import into a second glossary to verify full OOXML round-trip.
        exp_xlsx = client.get(f"/api/v1/glossaries/{gid}/terms/export?fmt=xlsx")
        assert exp_xlsx.status_code == 200
        assert exp_xlsx.content[:2] == b"PK"

        g2 = client.post(
            "/api/v1/glossaries",
            json={"name": "Clone", "source_lang": "zh", "target_lang": "en"},
        ).json()
        imp_xlsx = client.post(
            f"/api/v1/glossaries/{g2['id']}/terms/import",
            files={
                "file": (
                    "clone.xlsx",
                    exp_xlsx.content,
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        assert imp_xlsx.status_code == 200
        assert imp_xlsx.json()["created"] == 2

        detail = client.get(f"/api/v1/glossaries/{g2['id']}").json()
        assert len(detail["terms"]) == 2
        assert detail["terms"][0]["priority"] == 250


def test_translator_context_json_retry_and_glossary_enforcement():
    term = GlossaryTerm(
        id=10,
        glossary_id=uuid.uuid4(),
        source_term="词级时间戳",
        normalized_source="词级时间戳",
        target_term="word-level timestamps",
        priority=200,
    )

    class RetryGlossaryLLM:
        def __init__(self):
            self.prompts: list[str] = []

        def chat(self, messages, *, max_tokens: int) -> str:
            self.prompts.append(messages[-1]["content"])
            if len(self.prompts) == 1:
                return "bad json"
            if len(self.prompts) == 2:
                return json.dumps({"translation": "We support token timings."})
            return json.dumps({"translation": "We support MSTERM01."})

    llm = RetryGlossaryLLM()
    res = translate_segment_with_context(
        segment_id=1,
        source_text="我们支持词级时间戳。",
        prev_text="上一句介绍语音识别。",
        next_text="下一句介绍字幕导出。",
        summary_context="会议讨论字幕对齐技术。",
        target_lang="en",
        glossary_terms=[term],
        glossary_id=str(term.glossary_id),
        glossary_version=1,
        llm_provider=llm,
        model_name="stub-model",
        max_retries=2,
    )
    assert res.status == "DONE"
    assert res.hit_count == 1 and res.violation_count == 0
    assert "上一句介绍语音识别。" in llm.prompts[0]
    assert "下一句介绍字幕导出。" in llm.prompts[0]
    assert "会议讨论字幕对齐技术。" in llm.prompts[0]
    assert "word-level timestamps" in llm.prompts[0]
    assert res.translated_text == "We support word-level timestamps."
    assert "MSTERM01" in llm.prompts[2]
    assert "word-level timestamps" in llm.prompts[2]
    assert "下一句介绍字幕导出。" not in llm.prompts[2]

    class AlwaysBrokenLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            return "not-json"

    failed = translate_segment_with_context(
        segment_id=2,
        source_text="失败样本。",
        prev_text=None,
        next_text=None,
        summary_context=None,
        target_lang="en",
        glossary_terms=[],
        glossary_id=None,
        glossary_version=0,
        llm_provider=AlwaysBrokenLLM(),
        model_name="stub-model",
        max_retries=1,
    )
    assert failed.status == "FAILED"


def test_localize_pipeline_cache_bilingual_export_and_dashboard(database, monkeypatch, legacy_login):
    class ASRStub:
        def transcribe(self, path, *, language=None, word_timestamps=False):
            text = "系统支持术语库。并且支持双语字幕。"
            words = [
                {
                    "start": 0.1 + i * 0.3,
                    "end": 0.35 + i * 0.3,
                    "text": ch,
                    "probability": 0.95,
                }
                for i, ch in enumerate(text)
            ]
            return ChunkTranscription(
                text=text,
                segments=[{"start": 0.1, "end": 5.5, "text": text, "words": words}],
            )

    def extracted(_source, path):
        frames = 6 * jobs.SAMPLE_RATE
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, jobs.SAMPLE_RATE, frames, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * frames)
        return frames

    call_count = {"n": 0}
    term_v = {"val": "glossary"}

    class LocalizationLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            call_count["n"] += 1
            prompt = messages[0]["content"]
            if "CURRENT segment to translate: 系统支持术语库。" in prompt:
                return json.dumps({"translation": f"The system supports {term_v['val']}."})
            if "CURRENT segment to translate: 并且支持双语字幕。" in prompt:
                return json.dumps({"translation": "And supports bilingual subtitles."})
            return json.dumps({"translation": "Translated text."})

    monkeypatch.setattr(
        pipeline, "probe_media", lambda _: {"kind": "video", "audio_streams": 1}
    )
    monkeypatch.setattr(pipeline, "extract_audio", extracted)
    monkeypatch.setattr(pipeline, "get_asr_provider", ASRStub)
    monkeypatch.setattr(pipeline, "get_llm_provider", LocalizationLLM)
    monkeypatch.setattr(settings, "segment_llm_enabled", False)

    with TestClient(app) as client:
        legacy_login(client)
        glossary = client.post(
            "/api/v1/glossaries",
            json={"name": "Loc Glossary", "source_lang": "zh", "target_lang": "en"},
        ).json()
        gid = glossary["id"]
        client.post(
            f"/api/v1/glossaries/{gid}/terms",
            json={"source_term": "术语库", "target_term": "glossary"},
        )
        client.post(
            f"/api/v1/glossaries/{gid}/terms",
            json={"source_term": "双语字幕", "target_term": "bilingual subtitles"},
        )

        asset = client.post(
            "/api/v1/assets",
            files={"file": ("demo.mp4", b"fixture", "video/mp4")},
        ).json()
        job_res = client.post(
            "/api/v1/jobs",
            json={
                "asset_id": asset["id"],
                "type": "LOCALIZE",
                "language": "zh",
                "target_langs": ["en"],
                "glossary_id": gid,
            },
        )
        assert job_res.status_code == 202
        job_id = job_res.json()["id"]

        pipeline.run_job(jobs.claim(jobs.UUID(job_id)))
        detail = client.get(f"/api/v1/jobs/{job_id}").json()
        assert detail["status"] == "DONE"
        assert any(s["stage"] == "TRANSLATING" and s["status"] == "DONE" for s in detail["stages"])
        assert call_count["n"] == 2

        # Re-run via API without force -> 100% cache hit, zero extra LLM calls.
        monkeypatch.setattr("app.services.translations.get_llm_provider", LocalizationLLM)
        rerun_cached = client.post(
            f"/api/v1/jobs/{job_id}/translate",
            json={"target_lang": "en", "glossary_id": gid},
        )
        assert rerun_cached.status_code == 200
        assert rerun_cached.json()["cache_hits"] == 2
        assert call_count["n"] == 2

        # Bump glossary version by updating a term -> cache invalidates automatically!
        term_v["val"] = "terminology base"
        client.post(
            f"/api/v1/glossaries/{gid}/terms",
            json={"source_term": "术语库", "target_term": "terminology base"},
        )
        rerun_after_bump = client.post(
            f"/api/v1/jobs/{job_id}/translate",
            json={"target_lang": "en", "glossary_id": gid},
        )
        assert rerun_after_bump.status_code == 200
        assert rerun_after_bump.json()["cache_hits"] == 0
        assert call_count["n"] == 4

        # Patch one translation manually.
        tr_list = client.get(f"/api/v1/jobs/{job_id}/translations?target_lang=en").json()
        first_tr_id = tr_list["items"][0]["id"]
        patched = client.patch(
            f"/api/v1/translations/{first_tr_id}",
            json={"translated_text": "The platform supports terminology base."},
        )
        assert patched.status_code == 200
        assert patched.json()["translated_text"] == "The platform supports terminology base."

        # Bilingual SRT / VTT / ASS / JSON exports
        srt_bi = client.get(f"/api/v1/jobs/{job_id}/exports/srt?lang=en&bilingual=true")
        assert srt_bi.status_code == 200
        assert "系统支持术语库。" in srt_bi.text
        assert "The platform supports terminology base." in srt_bi.text

        vtt_mono = client.get(f"/api/v1/jobs/{job_id}/exports/vtt?lang=en&bilingual=false")
        assert vtt_mono.status_code == 200
        assert "The platform supports terminology base." in vtt_mono.text
        assert "系统支持术语库。" not in vtt_mono.text

        ass_bi = client.get(f"/api/v1/jobs/{job_id}/exports/ass?lang=en&bilingual=true")
        assert ass_bi.status_code == 200
        assert "\\N" in ass_bi.text
        assert client.post(f"/api/v1/jobs/{job_id}/exports", json={
            "format": "ass", "lang": "en", "bilingual": True,
        }).status_code == 201

        with Session(get_engine()) as session:
            subs = session.exec(select(SubtitleFile)).all()
            assert any(s.bilingual and s.language == "en" for s in subs)

        # Dashboard summary metrics
        dash = client.get("/api/v1/dashboard/summary")
        assert dash.status_code == 200
        body = dash.json()
        assert body["total_translations"] == 2
        assert body["total_expected_terms"] == 2
        assert body["glossary_consistency_rate"] >= 0.5


def test_alembic_0003_to_0004_populated_upgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "mig04.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    get_engine.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    try:
        command.upgrade(config, "0003_subtitles_and_editor")
        conn = sqlite3.connect(settings.db_path)
        aid = uuid.uuid4().hex
        jid = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO media_assets (id,filename,storage_path,size_bytes,sha256,created_at,updated_at) VALUES (?,?,?,?,?,1,1)",
            (aid, "v.mp4", "/tmp/v.mp4", 10, "sha"),
        )
        conn.execute(
            "INSERT INTO jobs (id,asset_id,type,language,idempotency_key,status,stage,progress,revision,attempts,created_at,updated_at,audio_frames,next_frame,segment_count) "
            "VALUES (?,?,?,?,?,?,?,100,1,1,1,1,0,0,0)",
            (jid, aid, "TRANSCRIBE", "zh", "k-mig04", JobStatus.DONE.value, JobStatus.DONE.value),
        )
        conn.commit()
        conn.close()

        command.upgrade(config, "head")
        command.check(config)
        assert jobs.get_job(uuid.UUID(jid))["target_langs"] == []
        command.downgrade(config, "0003_subtitles_and_editor")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        get_engine().dispose()
        get_engine.cache_clear()
