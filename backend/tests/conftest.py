from uuid import UUID

import pytest
from app.config import settings
from app.db import session as db_session
from app.db.session import get_engine, write_session
from app.db.teams import Role, TeamMember
from app.db.tenant import LEGACY_TEAM_ID


@pytest.fixture(autouse=True)
def isolate_database_url(monkeypatch):
    monkeypatch.setattr(settings, "database_url", None)
    monkeypatch.setattr(db_session, "_sqlite_for_tools", True)


@pytest.fixture
def legacy_login():
    def login(client):
        response = client.post(
            "/api/v1/auth/register",
            json={
                "email": "legacy@example.com",
                "password": "test-password",
                "display_name": "Legacy Owner",
            },
        )
        assert response.status_code == 201, response.text
        with write_session(get_engine()) as db:
            db.add(
                TeamMember(
                    team_id=LEGACY_TEAM_ID,
                    user_id=UUID(response.json()["id"]),
                    role=Role.OWNER,
                )
            )
        client.headers["X-Team-ID"] = str(LEGACY_TEAM_ID)

    return login
