import logging

from fastapi import Request
from fastapi.routing import APIRoute
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from ..db.session import get_engine, write_session
from ..services.accounts import audit
from .access import READ_METHODS

LOGGER = logging.getLogger(__name__)
# These POST endpoints read state, and recording chunks/heartbeats are telemetry.
QUIET = {"/api/meetings/sync", "/api/chunks", "/api/meetings/{mid}/heartbeat"}


def _record_success(request: Request, route: str) -> None:
    access = request.state.workspace
    target = (
        "/".join(str(value) for value in request.path_params.values())[:240] or None
    )
    try:
        with write_session(get_engine()) as db:
            audit(
                db,
                request,
                access.user_id,
                f"{request.method} {route}",
                team_id=access.team_id,
                target=target,
            )
    except SQLAlchemyError:
        LOGGER.exception("Audit write failed for %s", route)


class WorkspaceRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def audited(request: Request):
            response = await handle(request)
            if (
                request.method not in READ_METHODS
                and self.path not in QUIET
                and 200 <= response.status_code < 300
                and hasattr(request.state, "workspace")
                and not getattr(request.state, "skip_route_audit", False)
            ):
                await run_in_threadpool(_record_success, request, self.path)
            return response

        return audited
