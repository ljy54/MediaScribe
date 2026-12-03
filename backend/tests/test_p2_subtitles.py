import io
import json
import wave
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import ExportRecord, JobStatus, JobType, SubtitleFile, now_ms
from app.db.session import get_engine
from app.main import app
from app.pipeline import jobs as pipeline
from app.pipeline.segmenter import segment_transcript, visual_width, wrap_subtitle_lines
from app.providers.asr import ChunkTranscription
from app.providers.llm import LLMError
from app.services import exports as export_service
from app.services import jobs
from fastapi.testclient import TestClient
from sqlmodel import Session, select

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "p2.sqlite3")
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


def test_rule_segmentation_constraints_and_speaker_isolation():
    raw = [
        {
            "start_ms": 0,
            "end_ms": 4800,
            "speaker_id": 1,
            "text": "大家好，今天我们同步第二阶段的字幕切分与时间轴对齐工作。请注意时间约束和说话人边界。",
            "words": [
                {"start_ms": i * 110, "end_ms": i * 110 + 95, "text": ch, "probability": 0.95}
                for i, ch in enumerate(
                    "大家好，今天我们同步第二阶段的字幕切分与时间轴对齐工作。请注意时间约束和说话人边界。"
                )
            ],
        },
        {
            "start_ms": 5000,
            "end_ms": 14500,
            "speaker_id": 2,
            "text": "Sure, we should also ensure that every English subtitle cue stays concise, readable, and never exceeds two lines of forty-two characters across speakers.",
            "words": [
                {
                    "start_ms": 5000 + i * 380,
                    "end_ms": 5000 + i * 380 + 340,
                    "text": (" " if i > 0 else "") + w,
                    "probability": 0.92,
                }
                for i, w in enumerate(
                    ["Sure,", "we", "should", "also", "ensure", "that", "every", "English", "subtitle", "cue", "stays", "concise,", "readable,", "and", "never", "exceeds", "two", "lines", "of", "forty-two", "characters", "across", "speakers."]
                )
            ],
        },
    ]

    rows, metrics = segment_transcript(raw, media_duration_ms=15000, llm_provider=None)
    assert len(rows) >= 4
    assert metrics["llm_refined"] is False

    prev_end = 0
    for row in rows:
        assert row["start_ms"] >= prev_end
        assert row["start_ms"] < row["end_ms"] <= 15000
        prev_end = row["end_ms"]
        assert 1 <= len(row["lines"]) <= 2
        for line in row["lines"]:
            assert visual_width(line) <= 42.5
        if not row["timing_overflow"]:
            assert 1000 <= row["end_ms"] - row["start_ms"] <= 8000

    # Verify no cue mixes speaker 1 and speaker 2 text.
    speaker1_rows = [r for r in rows if r["speaker_id"] == 1]
    speaker2_rows = [r for r in rows if r["speaker_id"] == 2]
    assert speaker1_rows and speaker2_rows
    assert all("Sure" not in r["text"] for r in speaker1_rows)
    assert all("大家好" not in r["text"] for r in speaker2_rows)


def test_wrap_and_overflow_flagging():
    lines, overflow = wrap_subtitle_lines(
        "这是一个非常长而且没有标点符号的连续中文测试句子用来验证两行自动换行以及溢出检测是否准确生效覆盖全部边界情况"
    )
    assert len(lines) == 2
    assert overflow is True

    raw = [
        {
            "start_ms": 0,
            "end_ms": 300,
            "speaker_id": 1,
            "text": "嗯",
            "words": [{"start_ms": 0, "end_ms": 300, "text": "嗯", "probability": 0.9}],
        },
        {
            "start_ms": 320,
            "end_ms": 2000,
            "speaker_id": 2,
            "text": "好的收到",
            "words": [{"start_ms": 320, "end_ms": 2000, "text": "好的收到", "probability": 0.9}],
        },
    ]
    rows, _ = segment_transcript(raw, media_duration_ms=2000, llm_provider=None)
    assert rows[0]["timing_overflow"] is True  # Cannot reach 1000ms without overlapping speaker 2


def test_llm_refinement_schema_retry_and_fallback():
    raw = [
        {
            "start_ms": 0,
            "end_ms": 3600,
            "speaker_id": 1,
            "text": "首先讨论接口设计，然后确认数据库迁移。",
            "words": [
                {"start_ms": i * 180, "end_ms": i * 180 + 160, "text": ch, "probability": 0.9}
                for i, ch in enumerate("首先讨论接口设计，然后确认数据库迁移。")
            ],
        }
    ]

    class RetryingValidLLM:
        def __init__(self):
            self.calls = 0

        def chat(self, messages, *, max_tokens: int) -> str:
            self.calls += 1
            if self.calls == 1:
                return "not valid json"
            return json.dumps(
                [
                    {
                        "index": 0,
                        "text": "首先讨论接口设计，",
                        "start_ms": 0,
                        "end_ms": 1600,
                    },
                    {
                        "index": 1,
                        "text": "然后确认数据库迁移。",
                        "start_ms": 1620,
                        "end_ms": 3580,
                    },
                ],
                ensure_ascii=False,
            )

    llm = RetryingValidLLM()
    rows, metrics = segment_transcript(raw, media_duration_ms=3600, llm_provider=llm)
    assert llm.calls == 2
    assert metrics["llm_refined"] is True
    assert [r["text"] for r in rows] == ["首先讨论接口设计，", "然后确认数据库迁移。"]

    class BrokenLLM:
        def chat(self, messages, *, max_tokens: int) -> str:
            raise LLMError("upstream down", retryable=False)

    rows_fallback, metrics_fallback = segment_transcript(
        raw, media_duration_ms=3600, llm_provider=BrokenLLM()
    )
    assert metrics_fallback["llm_refined"] is False
    assert "".join(r["text"] for r in rows_fallback) == "首先讨论接口设计，然后确认数据库迁移。"


def test_pipeline_editor_undo_versions_and_exports(database, monkeypatch, legacy_login):
    class ASRStub:
        def transcribe(self, path, *, language=None, word_timestamps=False):
            text = "第一句测试内容在这里。第二句测试内容紧随其后。第三句用于合并验证。"
            words = [
                {
                    "start": 0.1 + i * 0.25,
                    "end": 0.3 + i * 0.25,
                    "text": ch,
                    "probability": 0.95,
                }
                for i, ch in enumerate(text)
            ]
            return ChunkTranscription(
                text=text,
                segments=[{"start": 0.1, "end": 8.5, "text": text, "words": words}],
            )

    def extracted(_source, path):
        frames = 9 * jobs.SAMPLE_RATE
        with wave.open(str(path), "wb") as wav:
            wav.setparams((1, 2, jobs.SAMPLE_RATE, frames, "NONE", "not compressed"))
            wav.writeframes(b"\0\0" * frames)
        return frames

    monkeypatch.setattr(
        pipeline, "probe_media", lambda _: {"kind": "video", "audio_streams": 1}
    )
    monkeypatch.setattr(pipeline, "extract_audio", extracted)
    monkeypatch.setattr(pipeline, "get_asr_provider", ASRStub)

    with TestClient(app) as client:
        legacy_login(client)
        meeting = client.post("/api/meetings", json={"title": "P2 Editor Meeting"}).json()
        upload = client.post(
            f"/api/meetings/{meeting['id']}/upload",
            files={"file": ("demo.mp4", b"fixture", "video/mp4")},
        )
        assert upload.status_code == 202
        job_id = upload.json()["job_id"]

        # Disable LLM summary step so the test stays self-contained offline.
        monkeypatch.setattr(
            pipeline,
            "get_llm_provider",
            lambda: type(
                "LLMStub",
                (),
                {"chat": staticmethod(lambda msgs, max_tokens=256: "## 纪要\n- 完成测试")},
            )(),
        )
        pipeline.run_job(jobs.claim(jobs.UUID(job_id)))

        detail = client.get(f"/api/v1/jobs/{job_id}").json()
        assert detail["status"] == "DONE"
        assert any(s["stage"] == "SEGMENTING" and s["status"] == "DONE" for s in detail["stages"])

        seg_res = client.get(f"/api/v1/jobs/{job_id}/segments").json()
        assert seg_res["total"] == 3
        assert seg_res["current_version"] == 2
        assert seg_res["can_undo"] is True
        first_seg = seg_res["items"][0]
        second_seg = seg_res["items"][1]

        # 1. Edit text + timestamps + assign speaker; reject overlap.
        bad_patch = client.patch(
            f"/api/v1/segments/{first_seg['id']}",
            json={"end_ms": second_seg["start_ms"] + 50},
        )
        assert bad_patch.status_code == 409

        good_patch = client.patch(
            f"/api/v1/segments/{first_seg['id']}",
            json={
                "text": "第一句已修改。",
                "start_ms": max(0, first_seg["start_ms"] - 50),
                "speaker_label": "Speaker 1",
            },
        )
        assert good_patch.status_code == 200
        assert good_patch.json()["item"]["text"] == "第一句已修改。"
        assert good_patch.json()["item"]["speaker_label"] == "Speaker 1"

        # 2. Rename speaker.
        seg_res = client.get(f"/api/v1/jobs/{job_id}/segments").json()
        sp_id = seg_res["speakers"][0]["id"]
        renamed = client.patch(
            f"/api/v1/jobs/{job_id}/speakers/{sp_id}",
            json={"label": "主持人"},
        )
        assert renamed.status_code == 200
        assert renamed.json()["speaker"]["label"] == "主持人"

        # 3. Split and merge.
        split_res = client.post(
            f"/api/v1/segments/{second_seg['id']}/split",
            json={"char_offset": 4},
        )
        assert split_res.status_code == 200
        assert split_res.json()["segment_count"] == 4
        split_ids = [item["id"] for item in split_res.json()["items"]]

        merge_res = client.post(
            f"/api/v1/jobs/{job_id}/segments/merge",
            json={"segment_ids": split_ids},
        )
        assert merge_res.status_code == 200
        assert merge_res.json()["segment_count"] == 3

        # 4. Save explicit version & multi-step undo & restore.
        saved = client.post(
            f"/api/v1/jobs/{job_id}/revisions", json={"note": "After merge"}
        )
        assert saved.status_code == 201
        saved_ver = saved.json()["version"]

        undo1 = client.post(f"/api/v1/jobs/{job_id}/segments/undo")
        assert undo1.status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}/segments").json()["total"] == 3

        undo2 = client.post(f"/api/v1/jobs/{job_id}/segments/undo")
        assert undo2.status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}/segments").json()["total"] == 4

        restored = client.post(
            f"/api/v1/jobs/{job_id}/revisions/{saved_ver}/restore"
        )
        assert restored.status_code == 200
        assert client.get(f"/api/v1/jobs/{job_id}/segments").json()["total"] == 3

        # Verify meeting transcript stayed in sync.
        mtg_res = client.get(f"/api/meetings/{meeting['id']}").json()
        assert "主持人: 第一句已修改。" in mtg_res["transcript_text"]

        # 5. Export SRT, VTT, ASS, TXT, JSON, MD + export history + media streaming.
        for fmt, marker in (
            ("srt", "-->"),
            ("vtt", "WEBVTT"),
            ("ass", "Dialogue:"),
            ("txt", "第一句已修改"),
            ("json", '"segments"'),
            ("md", "## Transcript"),
        ):
            dl = client.get(
                f"/api/v1/jobs/{job_id}/exports/{fmt}?include_speakers=true"
            )
            assert dl.status_code == 200
            assert marker in dl.text
            saved = client.post(f"/api/v1/jobs/{job_id}/exports", json={
                "format": fmt, "include_speakers": True,
            })
            assert saved.status_code == 201

        history = client.get(f"/api/v1/jobs/{job_id}/exports").json()["items"]
        assert len(history) == 6
        first_export_id = history[0]["id"]
        assert client.get(f"/api/v1/exports/{first_export_id}/download").status_code == 200

        with Session(get_engine()) as session:
            assert len(session.exec(select(SubtitleFile)).all()) == 3
            exp = session.get(ExportRecord, jobs.UUID(first_export_id))
            exp.expires_at = now_ms() - 1000
            session.add(exp)
            session.commit()

        assert export_service.sweep_expired_exports() == 1
        assert client.get(f"/api/v1/exports/{first_export_id}/download").status_code == 404

        media_res = client.get(f"/api/v1/assets/{detail['asset_id']}/media")
        assert media_res.status_code == 200


def test_alembic_0002_to_0003_upgrade_and_downgrade(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "mig.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    get_engine.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    try:
        command.upgrade(config, "0002_media_jobs")
        command.upgrade(config, "0003_subtitles_and_editor")
        command.upgrade(config, "head")
        asset = jobs.upload_asset(io.BytesIO(b"data"), "clip.mp4")
        job, _ = jobs.submit(asset.id, JobType.TRANSCRIBE, "zh")
        command.check(config)
        assert jobs.get_job(jobs.UUID(job["id"]))["status"] == JobStatus.QUEUED.value
        command.downgrade(config, "0002_media_jobs")
        command.upgrade(config, "head")
        command.check(config)
    finally:
        get_engine().dispose()
        get_engine.cache_clear()
