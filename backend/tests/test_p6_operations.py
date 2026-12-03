import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile

import pytest
from alembic import command
from alembic.config import Config
from app.config import settings
from app.db import session as db_session
from app.db.session import DatabaseConfigurationError, get_engine, write_session
from app.main import app
from app.observability import _scrub_event, log_context
from app.services import readiness
from fastapi.testclient import TestClient
from utils.workspace_backup import create, restore

API = "/api/v1"


@pytest.fixture
def deployment_db(tmp_path, monkeypatch):
    data = tmp_path / "data"
    monkeypatch.setattr(settings, "db_path", data / "db.sqlite3")
    monkeypatch.setattr(settings, "data_dir", data)
    get_engine.cache_clear()
    cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    command.upgrade(cfg, "head")
    try:
        yield tmp_path
    finally:
        get_engine().dispose()
        get_engine.cache_clear()


def _signup(client):
    response = client.post(
        API + "/auth/register",
        json={
            "email": "operator@example.com",
            "display_name": "Operator",
            "password": "temporary-test-password",
        },
    )
    assert response.status_code == 201, response.text


def test_application_startup_requires_mysql(tmp_path, monkeypatch):
    monkeypatch.setattr(db_session, "_sqlite_for_tools", False)
    sqlite_path = tmp_path / "db.sqlite3"
    monkeypatch.setattr(settings, "db_path", sqlite_path)
    get_engine.cache_clear()
    with pytest.raises(DatabaseConfigurationError, match="Set DATABASE_URL"), TestClient(app):
        pass
    assert not sqlite_path.exists()


def test_health_readiness_checks_migration_storage_and_redis(
    deployment_db, monkeypatch
):
    client = TestClient(app)
    assert client.get("/healthz").json() == {"status": "ok"}
    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {
        "database": "ok",
        "redis": "disabled",
        "storage": "ok",
    }
    assert len(ready.headers["x-request-id"]) == 32
    with write_session(get_engine()) as db:
        db.connection().exec_driver_sql(
            "UPDATE alembic_version SET version_num = 'stale'"
        )
    assert client.get("/readyz").json()["checks"]["database"] == "unavailable"
    monkeypatch.setattr(readiness.queue, "health", lambda: "unavailable")
    monkeypatch.setattr(settings, "min_storage_free_bytes", 2**63)
    assert client.get("/readyz").status_code == 503
    for state in client.get("/readyz").json()["checks"].values():
        assert state == "unavailable"
    assert client.get("/healthz").status_code == 200


def test_upload_early_authorization_limit_and_job_trace(deployment_db, monkeypatch):
    client = TestClient(app)
    assert client.post(API + "/assets", content=b"broken multipart").status_code == 401
    _signup(client)
    monkeypatch.setattr(settings, "max_upload_bytes", 8)
    assert (
        client.post(
            API + "/assets", files={"file": ("clip.wav", b"too-large", "audio/wav")}
        ).status_code
        == 413
    )
    upload = client.post(
        API + "/assets", files={"file": ("clip.wav", b"fixture", "audio/wav")}
    )
    assert upload.status_code == 201, upload.text
    job = client.post(
        API + "/jobs", json={"asset_id": upload.json()["id"], "type": "TRANSCRIBE"}
    )
    assert job.status_code == 202
    assert job.json()["trace_id"] == job.headers["x-request-id"]
    detail = client.get(f"{API}/jobs/{job.json()['id']}")
    assert detail.json()["trace_id"] == job.json()["trace_id"]
    assert detail.headers["x-request-id"] != job.headers["x-request-id"]


def test_backup_restore_rebases_media_checks_digests_and_never_overwrites(
    deployment_db,
):
    client = TestClient(app)
    _signup(client)
    data = settings.data_dir
    media = client.post(
        API + "/assets", files={"file": ("clip.wav", b"fixture", "audio/wav")}
    ).json()
    bundle = deployment_db / "workspace.zip"
    restored = deployment_db / "restored"
    assert create(data, settings.db_path, bundle)["files"] == 2
    with pytest.raises(FileExistsError):
        create(data, settings.db_path, bundle)
    assert restore(bundle, restored)["integrity"] == "ok"
    with pytest.raises(ValueError, match="new target"):
        restore(bundle, restored)
    with sqlite3.connect(restored / "db.sqlite3") as db:
        asset = db.execute(
            "SELECT storage_path FROM media_assets WHERE id = ?",
            (media["id"].replace("-", ""),),
        ).fetchone()
    assert Path(asset[0]).is_relative_to(restored)
    assert Path(asset[0]).read_bytes() == b"fixture"
    second = deployment_db / "edited.zip"
    with ZipFile(bundle) as original, ZipFile(second, "w") as edited:
        for name in original.namelist():
            content = original.read(name)
            edited.writestr(name, b"altered" if name.startswith("assets/") else content)
    with pytest.raises(ValueError, match="checksum"):
        restore(second, deployment_db / "broken")
    assert not (deployment_db / "broken").exists()


def test_sentry_event_does_not_carry_user_content():
    sensitive = "private-test-marker"
    payload = {
        "request": {
            "data": sensitive,
            "cookies": sensitive,
            "headers": {"Authorization": sensitive},
        },
        "user": {"email": sensitive},
        "breadcrumbs": [{"message": sensitive}],
        "exception": {"values": [{"type": "ValueError", "value": sensitive}]},
        "logentry": {"message": sensitive},
    }
    with log_context(trace_id="example-trace", job_id="example-job"):
        event = _scrub_event(payload, {})
    assert sensitive not in json.dumps(event)
    assert event["exception"]["values"][0]["type"] == "ValueError"
    assert event["tags"]["trace_id"] == "example-trace"


def test_worker_process_registers_team_foreign_keys(deployment_db):
    client = TestClient(app)
    _signup(client)
    upload = client.post(
        API + "/assets", files={"file": ("worker.wav", b"sample", "audio/wav")}
    )
    upload.raise_for_status()
    created = client.post(
        API + "/jobs", json={"asset_id": upload.json()["id"], "type": "TRANSCRIBE"}
    )
    created.raise_for_status()
    job = created.json()
    completed = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "from app.config import settings; from app.db import session; "
                "settings.database_url = None; session._sqlite_for_tools = True; "
                "from app.workers import main; from app.services.jobs import claim; from uuid import UUID; "
                "import sys; lease = claim(UUID(sys.argv[1])); assert lease and lease.trace_id == sys.argv[2]"
            ),
            job["id"],
            job["trace_id"],
        ],
        cwd=Path(__file__).resolve().parents[1],
        env={
            **os.environ,
            "APP_ENV": "development",
            "DB_PATH": str(settings.db_path),
            "DATA_DIR": str(settings.data_dir),
        },
        check=False,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr
    assert client.get(f"{API}/jobs/{job['id']}").json()["status"] == "INGESTING"
