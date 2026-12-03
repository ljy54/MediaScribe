import io
import json
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import JobStatus, JobType
from app.db.session import get_engine, write_session
from app.main import app
from app.models import Meeting
from app.pipeline import jobs as pipeline
from app.pipeline import media
from app.pipeline.timestamps import normalize_segments, window_frame_count
from app.providers.asr import ChunkTranscription
from app.services import jobs
from app.services.job_state import JobConflict, JobError, LeaseLost, check_transition
from fastapi.testclient import TestClient
from sqlmodel import Session

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "db_path", tmp_path / "meetings.sqlite3")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "diarization_enabled", False)
    monkeypatch.setattr(settings, "asr_window_seconds", 5)
    get_engine.cache_clear()
    config = Config(str(ROOT / "alembic.ini"))
    command.upgrade(config, "head")
    try:
        yield config
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def submit_asset():
    asset = jobs.upload_asset(io.BytesIO(b"fixture"), "video.mp4")
    return asset.id


@pytest.mark.parametrize(
    "current,target",
    [
        (JobStatus.QUEUED, JobStatus.DONE),
        (JobStatus.TRANSCRIBING, JobStatus.INGESTING),
        (JobStatus.DONE, JobStatus.CANCELED),
    ],
)
def test_rejects_illegal_status_change(current, target):
    with pytest.raises(JobConflict):
        check_transition(current, target, JobStatus.INGESTING)


def test_concurrent_idempotency(database):
    asset = submit_asset()
    with ThreadPoolExecutor(max_workers=6) as executor:
        results = list(
            executor.map(
                lambda _: jobs.submit(asset, JobType.TRANSCRIBE, "zh"), range(6)
            )
        )
    assert len({result["id"] for result, _ in results}) == 1
    assert sum(created for _, created in results) == 1
    assert jobs.submit(asset, JobType.TRANSCRIBE, "en")[0]["id"] != results[0][0]["id"]


def test_offset_and_word_clamping():
    segments = normalize_segments(
        [
            {
                "start": 0.035,
                "end": 3.5,
                "text": "你好",
                "words": [
                    {"start": 0.0, "end": 0.513, "text": "你", "probability": 0.8},
                    {"start": 0.53, "end": 4.0, "text": "好", "probability": 0.9},
                ],
            }
        ],
        start_frame=1_920_000,
        frames=48_000,
    )
    assert segments[0]["start_ms"] == 120035
    assert segments[0]["end_ms"] == 123000
    assert [(word["start_ms"], word["end_ms"]) for word in segments[0]["words"]] == [
        (120035, 120513),
        (120530, 123000),
    ]
    assert 4 * 16000 < window_frame_count(b"\0\0" * (5 * 16000), 5 * 16000) < 5 * 16000


def test_cancel_retry_and_expired_lease(database, monkeypatch):
    monkeypatch.setattr(settings, "job_max_attempts", 2)
    jobs.submit(submit_asset(), JobType.TRANSCRIBE, None)
    job_id = jobs.queued_ids(1)[0]
    first = jobs.claim(job_id)
    assert first
    with pytest.raises(JobConflict):
        jobs.retry(job_id)
    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, first)
        job.audio_frames = 320000
        jobs.finish_stage(session, job, JobStatus.TRANSCRIBING)
        jobs.record_window(
            session,
            job,
            [
                {
                    "start_ms": 50,
                    "end_ms": 1000,
                    "text": "已完成的一段",
                    "words": [],
                }
            ],
            160000,
        )
    jobs.cancel(job_id)
    with Session(get_engine()) as session, pytest.raises(LeaseLost):
        jobs.leased_job(session, first)
    jobs.retry(job_id)
    second = jobs.claim(job_id)
    assert second and second.token != first.token
    with write_session(get_engine()) as session:
        job = jobs.leased_job(session, second)
        assert job.stage == JobStatus.TRANSCRIBING
        assert job.next_frame == 160000
        job.lease_expires_at = 1
    jobs.heartbeat([second])
    jobs.recover_expired()
    queued = jobs.get_job(job_id)
    assert queued["status"] == "QUEUED"
    assert queued["error_code"] == "ERR_JOB_TIMEOUT"
    third = jobs.claim(job_id)
    assert third
    with write_session(get_engine()) as session:
        jobs.leased_job(session, third).lease_expires_at = 1
    jobs.recover_expired()
    assert jobs.get_job(job_id)["status"] == "FAILED"
    assert jobs.segments(job_id, 0, 10)["total"] == 1


def test_migrate_existing_p0_data(database):
    command.downgrade(database, "0001_meetings")
    meeting_id = uuid4()
    with get_engine().begin() as connection:
        connection.exec_driver_sql(
            "INSERT INTO meeting (id, title, transcript_text, done, started_at, last_activity, "
            "received_chunks, final_received, summary_task_queued, summary_length, summary_language_mode, "
            "diarization_attempted, client_processing, origin) VALUES "
            "(?, 'P0 meeting', 'original transcript', 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, "
            "0, 1, 0, 'narrative', 'auto', 0, 0, 'recorded')", (meeting_id.hex,),
        )
        connection.exec_driver_sql("DROP TABLE alembic_version")
    command.upgrade(database, "head")
    command.check(database)
    with Session(get_engine()) as session:
        assert session.get(Meeting, meeting_id).transcript_text == "original transcript"
        assert session.get(Meeting, meeting_id).done


def test_probe_rejects_a_video_with_no_audio(monkeypatch, tmp_path):
    source = tmp_path / "video.mp4"
    source.touch()
    monkeypatch.setattr(
        media, "run_media_tool", lambda _: b'{"streams":[{"codec_type":"video"}]}'
    )
    with pytest.raises(JobError, match="does not contain an audio"):
        media.probe_media(source)


def test_worker_pipeline_and_sse_replay(database, monkeypatch, legacy_login):
    class ASRStub:
        def transcribe(self, path, *, language=None, word_timestamps=False):
            assert word_timestamps and language == "zh"
            text = "这是一次用于验证媒体任务和时间戳对齐的普通话项目测试会议"
            return ChunkTranscription(
                text=text,
                segments=[
                    {
                        "start": 0.1,
                        "end": 1.0,
                        "text": text,
                        "words": [
                            {
                                "start": 0.1,
                                "end": 0.4,
                                "text": "这是",
                                "probability": 0.9,
                            }
                        ],
                    }
                ],
            )

    def extracted(_source, path):
        frames = 7 * jobs.SAMPLE_RATE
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
        asset = client.post(
            "/api/v1/assets", files={"file": ("video.mp4", b"fixture", "video/mp4")}
        )
        assert asset.status_code == 201
        payload = {"asset_id": asset.json()["id"], "language": "zh"}
        response = client.post("/api/v1/jobs", json=payload)
        assert response.status_code == 202
        existing = client.post("/api/v1/jobs", json=payload)
        assert (
            existing.status_code == 200
            and existing.json()["id"] == response.json()["id"]
        )
        job_id = jobs.queued_ids(1)[0]
        pipeline.run_job(jobs.claim(job_id))

        detail = client.get(f"/api/v1/jobs/{job_id}").json()
        assert detail["status"] == "DONE" and detail["progress"] == 100
        assert detail["duration_ms"] == 7000 and detail["segment_count"] == 2
        assert {item["stage"]: item["status"] for item in detail["stages"]} == {
            "INGESTING": "DONE",
            "TRANSCRIBING": "DONE",
            "DIARIZING": "SKIPPED",
            "SEGMENTING": "DONE",
            "TRANSLATING": "SKIPPED",
            "SUMMARIZING": "SKIPPED",
        }
        rows = client.get(f"/api/v1/jobs/{job_id}/segments").json()
        assert rows["items"][1]["words"][0]["start_ms"] > 4900
        assert client.post(f"/api/v1/jobs/{job_id}/cancel").status_code == 409

        stream = client.get(
            f"/api/v1/jobs/{job_id}/events", headers={"Last-Event-ID": "1"}
        )
        events = [
            json.loads(line.removeprefix("data: "))
            for line in stream.text.splitlines()
            if line.startswith("data: ")
        ]
        assert events[0]["status"] == "INGESTING"
        assert events[-1]["status"] == "DONE"
        assert [event["revision"] for event in events] == list(
            range(2, detail["revision"] + 1)
        )


def test_meeting_file_bridge_and_deletion(database, legacy_login):
    with TestClient(app) as client:
        legacy_login(client)
        meeting = client.post(
            "/api/meetings", json={"title": "An uploaded meeting"}
        ).json()
        url = f"/api/meetings/{meeting['id']}"
        first = client.post(
            url + "/upload", files={"file": ("in.webm", b"fixture", "video/webm")}
        )
        assert first.status_code == 202
        job_id = first.json()["job_id"]
        assert client.get(url).json()["job_id"] == job_id
        again = client.post(
            url + "/upload", files={"file": ("in.webm", b"fixture", "video/webm")}
        )
        assert again.json()["job_id"] == job_id
        assert client.delete(url).status_code == 204
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404
