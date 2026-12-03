import array
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db.jobs import Job, JobStatus, JobType, TranscriptSegment, Translation
from app.db.session import get_engine, write_session
from app.main import app
from app.pipeline import dubbing
from app.pipeline.jobs import run_job
from app.pipeline.media import probe_media
from app.pipeline.translator import compute_source_fingerprint
from app.services import jobs, video_exports
from app.services.job_state import JobError
from fastapi.testclient import TestClient
from sqlmodel import Session, select
from utils.workspace_backup import create as create_backup
from utils.workspace_backup import restore as restore_backup

API = "/api/v1"


def ffmpeg(*args):
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout


@pytest.fixture
def delivery(tmp_path, monkeypatch):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg and ffprobe are required for media integration tests")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "db_path", tmp_path / "media.sqlite3")
    get_engine.cache_clear()
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(config, "head")
    command.check(config)
    try:
        yield tmp_path
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def register(client, email):
    response = client.post(
        f"{API}/auth/register",
        json={
            "email": email,
            "password": "delivery-test-password",
            "display_name": "Editor",
        },
    )
    assert response.status_code == 201
    team_id = response.json()["teams"][0]["id"]
    client.headers["X-Team-ID"] = team_id
    return UUID(team_id)


def test_measured_tempo_and_overflow(delivery):
    clip = delivery / "long.wav"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:duration=0.8",
        "-ar",
        str(dubbing.SAMPLE_RATE),
        str(clip),
    )
    target_frames = 16_800
    fitted, frames, tempo = dubbing.fit_clip(
        clip, target_frames, delivery, lambda: None
    )
    assert 1 < tempo <= settings.dub_max_tempo
    assert dubbing.wav_frames(fitted) == frames <= target_frames
    with pytest.raises(JobError, match="Speech exceeds its time window"):
        dubbing.fit_clip(clip, 2_400, delivery, lambda: None)


def test_quality_and_real_ffmpeg_exports(delivery, monkeypatch):
    class DeterministicSpeech:
        name, model = "fixture-tts", "440-hz"
        fail_first_request = True

        def synthesize(self, text, *, voice, rate, output):
            if self.fail_first_request:
                self.fail_first_request = False
                raise JobError(
                    "ERR_TTS_PROVIDER", "Transient synthesis error", retryable=True
                )
            ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=0.42", str(output))

    if os.getenv("MEDIA_TEST_LIVE_EDGE") != "1":
        monkeypatch.setattr(video_exports, "get_tts_provider", DeterministicSpeech)
        monkeypatch.setattr(dubbing, "sleep", lambda _: None)
    source = delivery / "source.mp4"
    ffmpeg(
        "-f",
        "lavfi",
        "-i",
        "color=c=black:s=320x180:r=25",
        "-f",
        "lavfi",
        "-i",
        "anullsrc=r=24000:cl=mono",
        "-t",
        "6",
        "-c:v",
        "libx264",
        "-c:a",
        "aac",
        str(source),
    )
    owner = TestClient(app)
    stranger = TestClient(app)
    team = register(owner, "owner@example.com")
    register(stranger, "stranger@example.com")
    with source.open("rb") as file:
        asset = jobs.upload_asset(file, "Source [test].mp4", team_id=team)
    with write_session(get_engine()) as session:
        asset.media_info = probe_media(source)
        session.merge(asset)
        parent = Job(
            team_id=team,
            asset_id=asset.id,
            type=JobType.LOCALIZE,
            idempotency_key="deliver",
            status=JobStatus.DONE,
            stage=JobStatus.DONE,
            target_langs=["en"],
            language="zh",
            audio_frames=6 * jobs.SAMPLE_RATE,
        )
        session.add(parent)
        session.flush()
        parent_id = parent.id
        for position, (start, end, original, target) in enumerate(
            [
                (500, 1200, "你好。", "Hello."),
                (2800, 4400, "谢谢。", "Thanks."),
            ]
        ):
            segment = TranscriptSegment(
                job_id=parent_id,
                position=position,
                start_ms=start,
                end_ms=end,
                text=original,
            )
            session.add(segment)
            session.flush()
            session.add(
                Translation(
                    job_id=parent_id,
                    segment_id=segment.id,
                    target_lang="en",
                    translated_text=target,
                    source_fingerprint=compute_source_fingerprint(original),
                    cache_key=f"cue-{position}",
                    model="fixture",
                )
            )
    prefix = f"{API}/jobs/{parent_id}"
    assert stranger.get(f"{prefix}/subtitle-quality?lang=en").status_code == 404
    quality = owner.get(f"{prefix}/subtitle-quality?lang=en").json()
    cue = quality["cues"][0]
    assert cue["issues"] == ["DURATION"]
    assert not quality["ready"]
    params = {"lang": "en", "version": quality["version"]}
    invalid = owner.post(f"{prefix}/video-exports", json=params)
    assert invalid.status_code == 409
    assert invalid.json()["code"] == "ERR_SUBTITLE_QUALITY"
    reviewed = owner.post(
        f"{prefix}/subtitle-quality/reviews",
        json={
            **params,
            "cue_id": cue["id"],
            "reason": "Short greeting reads comfortably.",
        },
    )
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["ready"]
    vtt = owner.get(f"{prefix}/exports/vtt?lang=en&bilingual=true&inline=true")
    srt = owner.post(
        f"{prefix}/exports",
        json={
            "format": "srt",
            "lang": "en",
            "bilingual": True,
            "subtitle_version": quality["version"],
        },
    )
    assert srt.status_code == 201
    assert srt.json()["options"]["subtitle_version"] == quality["version"]
    assert "你好。" in vtt.text and "00:00:00.500" in vtt.text

    def run(response):
        assert response.status_code == 202, response.text
        job_id = response.json()["id"]
        run_job(jobs.claim(UUID(job_id)))
        result = owner.get(f"{API}/jobs/{job_id}").json()
        assert result["status"] == "DONE", result.get("error_message")
        return result

    video = run(owner.post(f"{prefix}/video-exports", json=params))
    duplicate = owner.post(f"{prefix}/video-exports", json=params)
    assert duplicate.status_code == 200 and duplicate.json()["id"] == video["id"]
    file_url = f"{API}/exports/{video['export_ids'][0]}/download"
    assert stranger.get(file_url).status_code == 404
    mp4 = owner.get(file_url)
    assert mp4.status_code == 200 and mp4.headers["content-type"] == "video/mp4"
    burnt = delivery / "burnt.mp4"
    burnt.write_bytes(mp4.content)
    # The background is black. A nonblack decoded caption frame proves libass drew visible pixels.
    assert (
        max(
            ffmpeg(
                "-ss",
                "0.9",
                "-i",
                str(burnt),
                "-frames:v",
                "1",
                "-f",
                "rawvideo",
                "-pix_fmt",
                "gray",
                "pipe:1",
            )
        )
        > 100
    )

    dub = {"voice": "en-US-JennyNeural", **params}
    clip = run(owner.post(f"{prefix}/dub-clips", json={**dub, "cue_id": cue["id"]}))
    record_url = f"{API}/exports/{clip['export_ids'][0]}/download"
    assert owner.get(record_url).content.startswith(b"RIFF")
    regen = run(
        owner.post(
            f"{prefix}/dub-clips", json={**dub, "cue_id": cue["id"], "regenerate": True}
        )
    )
    assert regen["export_ids"] != clip["export_ids"]

    queued = owner.post(
        f"{prefix}/video-exports", json={**dub, "mode": "dub", "mix": "duck"}
    )
    job_id = UUID(queued.json()["id"])
    assert owner.post(f"{API}/jobs/{job_id}/cancel").json()["status"] == "CANCELED"
    assert jobs.claim(job_id) is None
    assert owner.post(f"{API}/jobs/{job_id}/retry").json()["status"] == "QUEUED"
    lease = jobs.claim(job_id)
    with write_session(get_engine()) as session:
        session.get(Job, job_id).lease_expires_at = 0
    jobs.recover_expired()
    run_job(lease)
    assert owner.get(f"{API}/jobs/{job_id}").json()["status"] == "QUEUED"
    run_job(jobs.claim(job_id))
    result = owner.get(f"{API}/jobs/{job_id}").json()
    assert result["status"] == "DONE", result.get("error_message")
    assert result["stages"][0]["metrics"]["tts_cache_hits"] >= 1
    mp4_id, caption_id = result["export_ids"]
    caption = owner.get(f"{API}/exports/{caption_id}/download").text
    assert "Hello." in caption and "你好。" not in caption
    dubbed = delivery / "dubbed.mp4"
    dubbed.write_bytes(owner.get(f"{API}/exports/{mp4_id}/download").content)
    records = owner.get(f"{prefix}/exports").json()["items"]
    sidecar = next(item for item in records if item["id"] == caption_id)
    decoded = array.array(
        "h",
        ffmpeg(
            "-i",
            str(dubbed),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            "24000",
            "-f",
            "s16le",
            "pipe:1",
        ),
    )
    assert max(map(abs, decoded)) < 32767
    measured = []
    for timing in sidecar["options"]["audio_timings"]:
        start, end = timing["start_ms"], timing["end_ms"]
        voiced_ms = [
            at
            for at in range(max(0, start - 230), end + 230, 10)
            if any(abs(sample) > 350 for sample in decoded[24 * at : 24 * (at + 10)])
        ]
        assert voiced_ms
        measured.extend((abs(start - voiced_ms[0]), abs(end - voiced_ms[-1] - 10)))
    print(f"Decoded audio / caption max deviation: {max(measured)} ms")
    assert max(measured) <= 200

    with Session(get_engine()) as session:
        tr = session.exec(
            select(Translation).where(Translation.job_id == parent_id)
        ).first()
        tr_id = tr.id
    edited = owner.patch(
        f"{API}/translations/{tr_id}", json={"translated_text": "Hello there."}
    )
    assert edited.status_code == 200, edited.text
    records = owner.get(f"{prefix}/exports").json()["items"]
    assert next(item for item in records if item["id"] == video["export_ids"][0])[
        "is_historical"
    ]
    assert owner.get(file_url).status_code == 200

    archive = delivery.with_suffix(".zip")
    destination = delivery.with_name("restored-delivery")
    create_backup(delivery, settings.db_path, archive)
    restore_backup(archive, destination)
    with sqlite3.connect(destination / "db.sqlite3") as restored:
        restored_path = restored.execute(
            "SELECT storage_path FROM exports WHERE id = ?", (UUID(mp4_id).hex,)
        ).fetchone()[0]
    assert Path(restored_path).is_relative_to(destination)
    assert Path(restored_path).read_bytes() == dubbed.read_bytes()
