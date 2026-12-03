import getpass
from contextlib import contextmanager

import httpx


@contextmanager
def smoke_client(url: str, email: str, team_id: str | None, password: str):
    headers = {"X-Team-ID": team_id} if team_id else {}
    with httpx.Client(base_url=url, timeout=60, headers=headers) as client:
        response = client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        response.raise_for_status()
        try:
            yield client
        finally:
            try:
                client.post("/api/v1/auth/logout")
            except httpx.HTTPError:
                pass


def add_auth_arguments(parser):
    parser.add_argument(
        "--email", required=True, help="Email of a registered MediaScribe user"
    )
    parser.add_argument(
        "--team-id", help="Workspace ID. Defaults to the account's first workspace."
    )


def smoke_password() -> str:
    return getpass.getpass("MediaScribe password: ")


def refresh(client: httpx.Client) -> None:
    client.post("/api/v1/auth/refresh").raise_for_status()


def get_json(client: httpx.Client, path: str, **options) -> dict:
    response = client.get(path, **options)
    if response.status_code == 401:
        refresh(client)
        response = client.get(path, **options)
    response.raise_for_status()
    return response.json()
