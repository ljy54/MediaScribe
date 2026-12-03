import datetime as dt
import io
import math
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic import command
from app.config import settings
from app.db.jobs import (
    Glossary,
    GlossaryTerm,
    Job,
    JobType,
    Lease,
    MediaAsset,
    TranscriptRevision,
)
from app.db.migrations import migration_config, upgrade
from app.db.session import build_engine, build_mysql_engine, get_engine, write_session
from app.db.teams import Team, TeamMember, User
from app.db.tenant import LEGACY_TEAM_ID
from app.main import app
from app.models import Meeting, MeetingTombstone
from app.providers.llm import LLMError
from app.services import glossaries, jobs, knowledge_search, maintenance
from app.services.accounts import PASSWORDS
from app.services.job_state import LeaseLost
from app.services.knowledge_index import sync_workspace
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select
from utils.import_sqlite_to_mysql import import_workspace


@pytest.fixture
def empty_mysql_workspace(tmp_path, monkeypatch):
    server_url = os.getenv("MEDIASCRIBE_TEST_MYSQL_URL")
    if not server_url:
        if os.getenv("MEDIASCRIBE_REQUIRE_MYSQL_TESTS") == "1":
            pytest.fail("MEDIASCRIBE_TEST_MYSQL_URL is required for this run")
        pytest.skip("Set MEDIASCRIBE_TEST_MYSQL_URL for MySQL integration tests")
    schema = "mediascribe_pytest_" + uuid4().hex
    admin = build_mysql_engine(server_url)
    url = (
        make_url(server_url).set(database=schema).render_as_string(hide_password=False)
    )
    with admin.begin() as connection:
        connection.exec_driver_sql(f"CREATE DATABASE `{schema}`")
    monkeypatch.setattr(settings, "database_url", SecretStr(url))
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    get_engine.cache_clear()
    db = get_engine()
    try:
        yield db
    finally:
        db.dispose()
        get_engine.cache_clear()
        with admin.begin() as connection:
            connection.exec_driver_sql(f"DROP DATABASE `{schema}`")
        admin.dispose()


@pytest.fixture
def mysql_workspace(empty_mysql_workspace):
    upgrade(empty_mysql_workspace)
    return empty_mysql_workspace


def test_baseline_can_be_retried_after_trigger_creation_denied(empty_mysql_workspace):
    admin = empty_mysql_workspace
    name = "ms_no_trigger_" + uuid4().hex[:18]
    account = f"'{name}'@'%'"
    password = uuid4().hex
    restricted_url = admin.url.set(username=name, password=password)
    restricted = build_mysql_engine(
        restricted_url.render_as_string(hide_password=False)
    )
    with admin.begin() as connection:
        connection.execute(
            sa.text(f"CREATE USER {account} IDENTIFIED BY :password"),
            {"password": password},
        )
    try:
        with admin.begin() as connection:
            connection.execute(
                sa.text(f"""
                GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, DROP, ALTER, INDEX, REFERENCES
                ON `{admin.url.database}`.* TO {account}
            """)
            )
        with pytest.raises(OperationalError) as denied:
            upgrade(restricted)
        code = denied.value.orig.args[0]
        # A server that restricts triggers under binary logging may report 1419 first.
        assert code in {1142, 1419}
        assert sa.inspect(admin).get_table_names() == ["alembic_version"]
        with admin.connect() as connection:
            assert (
                connection.exec_driver_sql(
                    "SELECT version_num FROM alembic_version"
                ).first()
                is None
            )

        if code == 1142:
            with admin.begin() as connection:
                connection.execute(
                    sa.text(f"GRANT TRIGGER ON `{admin.url.database}`.* TO {account}")
                )
            restricted.dispose()
            upgrade(restricted)
        else:
            upgrade(admin)
        with admin.connect() as connection:
            revision = connection.exec_driver_sql(
                "SELECT version_num FROM alembic_version"
            ).scalar_one()
        assert revision == "0002_mysql_derived_job_cascade"
    finally:
        restricted.dispose()
        with admin.begin() as connection:
            connection.execute(sa.text(f"DROP USER {account}"))


def test_upgrade_preserves_existing_job_tree(empty_mysql_workspace):
    engine = empty_mysql_workspace
    config = migration_config("mysql")
    config.attributes["engine"] = engine
    command.upgrade(config, "0001_mysql_baseline")
    with write_session(engine) as db:
        asset = MediaAsset(
            filename="original.wav",
            storage_path="original.wav",
            size_bytes=1,
            sha256="sample",
        )
        db.add(asset)
        db.flush()
        parent = Job(
            asset_id=asset.id, type=JobType.TRANSCRIBE, idempotency_key="parent"
        )
        db.add(parent)
        db.flush()
        child = Job(
            asset_id=asset.id,
            type=JobType.TRANSLATE,
            idempotency_key="child",
            parent_job_id=parent.id,
        )
        db.add(child)

    upgrade(engine)
    command.downgrade(config, "0001_mysql_baseline")
    upgrade(engine)
    upgrade(engine)
    with write_session(engine) as db:
        assert db.get(Job, child.id).parent_job_id == parent.id
        assert (
            db.connection()
            .exec_driver_sql("SELECT @@SESSION.foreign_key_checks")
            .scalar_one()
            == 1
        )
        db.delete(db.get(Job, parent.id))
    with Session(engine) as db:
        assert db.get(Job, parent.id) is None
        assert db.get(Job, child.id) is None


def _schema_invariants(inspector, table, *, sqlite_job_trigger=False):
    primary = tuple(inspector.get_pk_constraint(table)["constrained_columns"])
    columns = {
        column["name"]: column["nullable"] and column["name"] not in primary
        for column in inspector.get_columns(table)
        if (table, column["name"]) != ("glossary_terms", "normalized_source_hash")
    }
    foreign_keys = set()
    for fk in inspector.get_foreign_keys(table):
        options = fk["options"]
        delete = options.get("ondelete", "RESTRICT").replace("NO ACTION", "RESTRICT")
        update = options.get("onupdate", "RESTRICT").replace("NO ACTION", "RESTRICT")
        if (
            sqlite_job_trigger
            and table == "jobs"
            and fk["constrained_columns"] == ["parent_job_id"]
        ):
            delete = "CASCADE"
        foreign_keys.add(
            (
                tuple(fk["constrained_columns"]),
                fk["referred_table"],
                tuple(fk["referred_columns"]),
                delete,
                update,
            )
        )
    unique_keys = [*inspector.get_unique_constraints(table)]
    unique_keys.extend(
        index for index in inspector.get_indexes(table) if index["unique"]
    )
    unique_columns = {
        frozenset(
            "normalized_source"
            if (table, column) == ("glossary_terms", "normalized_source_hash")
            else column
            for column in key["column_names"]
        )
        for key in unique_keys
    }
    return columns, primary, foreign_keys, unique_columns


def test_sqlite_and_mysql_schema_invariants(mysql_workspace, tmp_path):
    sqlite = build_engine(tmp_path / "schema.sqlite3")
    try:
        upgrade(sqlite)
        source = sa.inspect(sqlite)
        target = sa.inspect(mysql_workspace)
        tables = set(source.get_table_names()) - {"alembic_version"}
        tables = {
            name
            for name in tables
            if name != "kb_fts" and not name.startswith("kb_fts_")
        }
        assert tables == set(target.get_table_names()) - {
            "alembic_version",
            "app_write_lock",
        }
        with sqlite.connect() as connection:
            trigger_sql = connection.exec_driver_sql(
                "SELECT sql FROM sqlite_master WHERE type = 'trigger' AND name = 'jobs_delete_derived'"
            ).scalar_one_or_none()
        sqlite_job_trigger = bool(
            trigger_sql
            and "DELETE FROM jobs WHERE parent_job_id = OLD.id" in trigger_sql
        )
        for table in sorted(tables):
            assert _schema_invariants(
                source, table, sqlite_job_trigger=sqlite_job_trigger
            ) == (_schema_invariants(target, table)), table
    finally:
        sqlite.dispose()


@pytest.mark.parametrize(
    "corrupt_revision", [False, True], ids=["roundtrip", "rollback"]
)
def test_snapshot_import_preserves_accounts_media_and_job_relationships(
    mysql_workspace, tmp_path, corrupt_revision
):
    source_path = tmp_path / "legacy.sqlite3"
    source = build_engine(source_path)
    upgrade(source)
    (tmp_path / "assets").mkdir()
    media = tmp_path / "assets" / "fixture.wav"
    media.write_bytes(b"media fixture")
    with Session(source, expire_on_commit=False) as session:
        user = User(
            email="migrated@example.com",
            display_name="迁移用户",
            password_hash=PASSWORDS.hash("migration-password"),
        )
        asset = MediaAsset(
            filename=media.name,
            storage_path=str(media),
            size_bytes=media.stat().st_size,
            sha256="fixture",
        )
        session.add_all([user, asset])
        glossary = Glossary(name="测试术语库", source_lang="ar", target_lang="zh")
        session.add(glossary)
        session.flush()
        full_term = "ﷺ" * 60
        normalized = glossaries.normalize_term(full_term)
        assert len(normalized) > 700
        session.add(
            GlossaryTerm(
                glossary_id=glossary.id,
                source_term=full_term,
                normalized_source=normalized,
                target_term="测试",
            )
        )
        session.add(TeamMember(team_id=LEGACY_TEAM_ID, user_id=user.id, role="OWNER"))
        parent = Job(
            asset_id=asset.id, type=JobType.TRANSCRIBE, idempotency_key="parent"
        )
        session.add(parent)
        session.flush()
        start = 0.015000000000000001
        revision = TranscriptRevision(
            job_id=parent.id,
            version=1,
            source="pipeline",
            snapshot={"segments": [{"words": [{"start": start}]}]},
        )
        session.add(revision)
        child = Job(
            asset_id=asset.id,
            parent_job_id=parent.id,
            type=JobType.TRANSLATE,
            idempotency_key="child",
        )
        session.add(child)
        session.commit()
    source.dispose()
    original = source_path.read_bytes()

    upgrade(mysql_workspace)
    new_root = tmp_path / "mysql-media"
    shutil.copytree(media.parent, new_root / "assets")
    if corrupt_revision:
        with mysql_workspace.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TRIGGER test_change_revision BEFORE INSERT ON transcript_revisions
                FOR EACH ROW SET NEW.snapshot = JSON_SET(NEW.snapshot, '$.segments[0].words[0].start', 0.5)
            """)
        with pytest.raises(ValueError, match=r"transcript_revisions\.snapshot"):
            import_workspace(source_path, mysql_workspace, runtime_root=str(new_root))
        with Session(mysql_workspace) as db:
            assert db.exec(select(Job.id)).first() is None
            assert db.exec(select(User.id)).first() is None
        assert source_path.read_bytes() == original
        return

    counts = import_workspace(source_path, mysql_workspace, runtime_root=str(new_root))
    assert counts["users"] == 1 and counts["jobs"] == 2 and counts["media_assets"] == 1
    assert counts["glossary_terms"] == 1
    assert source_path.read_bytes() == original
    with Session(mysql_workspace) as db:
        assert db.get(Job, child.id).parent_job_id == parent.id
        saved = db.get(TranscriptRevision, revision.id).snapshot
        assert saved["segments"][0]["words"][0]["start"] == pytest.approx(
            start, abs=math.ulp(start), rel=0
        )
        assert db.exec(select(GlossaryTerm)).one().normalized_source == normalized
        asset_path = Path(db.get(MediaAsset, asset.id).storage_path)
        assert asset_path == new_root / "assets" / media.name
        assert asset_path.read_bytes() == media.read_bytes()
    with pytest.raises(ValueError, match="The target has data"):
        import_workspace(source_path, mysql_workspace)
    with TestClient(app) as client:
        assert client.get("/readyz").status_code == 200
        assert (
            client.post(
                "/api/v1/auth/login",
                json={"email": user.email, "password": "migration-password"},
            ).status_code
            == 200
        )

    get_engine().dispose()
    get_engine.cache_clear()
    with pytest.MonkeyPatch.context() as rollback:
        rollback.setattr(settings, "database_url", None)
        rollback.setattr(settings, "db_path", source_path)
        with TestClient(app) as client:
            assert client.get("/readyz").status_code == 200
            assert (
                client.post(
                    "/api/v1/auth/login",
                    json={"email": user.email, "password": "migration-password"},
                ).status_code
                == 200
            )
        get_engine().dispose()
        get_engine.cache_clear()


@pytest.mark.parametrize(
    ("operation", "reason"),
    [
        ("delete", "deleted"),
        ("make-private", "made_private"),
        ("unpublish", "deleted"),
        ("retention", "retention"),
        ("share-expiry", "expired"),
    ],
)
def test_meeting_removal_cascades_to_derived_jobs(
    mysql_workspace, legacy_login, operation, reason
):
    now = dt.datetime.now(dt.UTC).replace(tzinfo=None)
    with write_session(mysql_workspace) as db:
        meeting = Meeting(
            title="Meeting with translation and render jobs",
            done=True,
            origin="published"
            if operation in {"unpublish", "share-expiry"}
            else "recorded",
            started_at=now - dt.timedelta(days=366)
            if operation == "retention"
            else now,
            expires_at=now - dt.timedelta(minutes=1)
            if operation == "share-expiry"
            else None,
        )
        # Keep the asset independent so its own cascade cannot mask a broken parent FK.
        asset = MediaAsset(
            filename="sample.wav",
            storage_path="sample.wav",
            size_bytes=1,
            sha256="sample",
        )
        db.add_all([meeting, asset])
        db.flush()
        source = Job(
            asset_id=asset.id,
            meeting_id=meeting.id,
            type=JobType.TRANSCRIBE,
            idempotency_key="source",
        )
        db.add(source)
        db.flush()
        translation = Job(
            asset_id=asset.id,
            parent_job_id=source.id,
            type=JobType.TRANSLATE,
            idempotency_key="translation",
        )
        render = Job(
            asset_id=asset.id,
            parent_job_id=source.id,
            type=JobType.RENDER,
            idempotency_key="render",
        )
        unrelated = Job(
            asset_id=asset.id, type=JobType.TRANSCRIBE, idempotency_key="unrelated"
        )
        db.add_all([translation, render, unrelated])

    path = f"/api/meetings/{meeting.id}"
    if operation == "retention":
        maintenance.purge_old_meetings()
    elif operation == "share-expiry":
        maintenance.sweep_expired_shares()
    else:
        with TestClient(app, raise_server_exceptions=False) as client:
            legacy_login(client)
            if operation == "delete":
                assert client.delete(path).status_code == 204
            elif operation == "make-private":
                assert client.post(f"{path}/make-private").status_code == 200
            else:
                assert client.delete(f"{path}/publish").status_code == 200

    with Session(mysql_workspace) as db:
        assert db.get(Meeting, meeting.id) is None
        assert db.get(MeetingTombstone, meeting.id).reason == reason
        assert set(db.exec(select(Job.id))) == {unrelated.id}
        assert db.get(MediaAsset, asset.id) is not None


def test_independent_mysql_claims_and_expired_lease(mysql_workspace):
    asset = jobs.upload_asset(io.BytesIO(b"content"), "sample.wav")
    with ThreadPoolExecutor(max_workers=6) as threads:
        results = list(
            threads.map(
                lambda _: jobs.submit(asset.id, JobType.TRANSCRIBE, "zh"), range(6)
            )
        )
    assert sum(created for _, created in results) == 1
    job_id = UUID(results[0][0]["id"])

    program = (
        "import sys; from uuid import UUID; from app.services import jobs; "
        "from app.db import teams; input(); print(int(jobs.claim(UUID(sys.argv[1])) is not None))"
    )
    environment = {
        **os.environ,
        "DATABASE_URL": settings.database_url.get_secret_value(),
    }
    with (
        subprocess.Popen(
            [sys.executable, "-c", program, str(job_id)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=environment,
        ) as first,
        subprocess.Popen(
            [sys.executable, "-c", program, str(job_id)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=environment,
        ) as second,
        ThreadPoolExecutor(max_workers=2) as threads,
    ):

        def read_claim(process):
            try:
                return process.communicate("\n", timeout=20)[0].strip()
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise

        outputs = list(threads.map(read_claim, (first, second)))
        assert first.returncode == second.returncode == 0
    assert sorted(outputs) == ["0", "1"]

    with write_session(mysql_workspace) as session:
        job = session.get(Job, job_id)
        old_token = job.lease_token
        job.lease_expires_at = 1
    jobs.recover_expired()
    next_lease = jobs.claim(job_id)
    assert next_lease.token != old_token
    with write_session(mysql_workspace) as session, pytest.raises(LeaseLost):
        jobs.leased_job(session, Lease(job_id, old_token))


def test_mysql_write_lock_retries_acquisition_after_timeout(
    mysql_workspace, monkeypatch
):
    monkeypatch.setattr(settings, "mysql_lock_wait_seconds", 1)
    mysql_workspace.dispose()
    timed_out = Event()

    @sa.event.listens_for(mysql_workspace, "handle_error")
    def observe_timeout(context):
        if context.original_exception.args[0] == 1205:
            timed_out.set()

    def write():
        with write_session(mysql_workspace) as db:
            db.add(Team(name="Write after timeout"))

    with ThreadPoolExecutor(max_workers=1) as worker:
        with mysql_workspace.begin() as blocker:
            blocker.exec_driver_sql(
                "SELECT id FROM app_write_lock WHERE id = 1 FOR UPDATE"
            )
            future = worker.submit(write)
            assert timed_out.wait(timeout=5), "Expected a one-second MySQL lock timeout"
        future.result(timeout=5)
    with Session(mysql_workspace) as db:
        assert db.exec(select(Team).where(Team.name == "Write after timeout")).one()


def test_mysql_backup_status_is_visible(mysql_workspace, caplog):
    maintenance.backup_database()
    assert "MySQL and media backups must be scheduled externally" in caplog.text


def test_mysql_search_retrieves_short_terms_and_invalidates_edits(
    mysql_workspace, monkeypatch
):
    class OfflineEmbeddings:
        semantic = False

        def embed(self, _texts):
            raise LLMError("offline")

    with write_session(mysql_workspace) as db:
        other_team = Team(name="其他工作区")
        db.add(other_team)
        db.flush()
        db.add(
            Meeting(
                team_id=LEGACY_TEAM_ID,
                title="锚 AI",
                transcript_text="锚 AI",
                done=True,
            )
        )
        db.add(
            Meeting(team_id=other_team.id, title="锚", transcript_text="锚", done=True)
        )
    sync_workspace(LEGACY_TEAM_ID)
    sync_workspace(other_team.id)
    monkeypatch.setattr(knowledge_search, "get_embedding_provider", OfflineEmbeddings)
    results = knowledge_search.search(LEGACY_TEAM_ID, "锚")
    assert results and all(row.document.team_id == LEGACY_TEAM_ID for row in results)
    assert knowledge_search.search(LEGACY_TEAM_ID, "AI")

    with write_session(mysql_workspace) as db:
        meeting = db.exec(
            select(Meeting).where(Meeting.team_id == LEGACY_TEAM_ID)
        ).one()
        meeting.title = "更新"
        meeting.transcript_text = "更新"
    assert not knowledge_search.search(LEGACY_TEAM_ID, "锚")
    assert knowledge_search.search(other_team.id, "锚")
