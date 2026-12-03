from collections import OrderedDict
from threading import Lock
from time import monotonic
from typing import Literal
from uuid import UUID

import sentry_sdk
from fastapi import APIRouter
from pydantic import BaseModel

from ..config import settings
from .access import Workspace

router = APIRouter(prefix="/api/v1", tags=["telemetry"])
_recent: OrderedDict[UUID, float] = OrderedDict()
_recent_lock = Lock()


class BrowserError(BaseModel):
    kind: Literal["exception", "unhandled_rejection"]
    name: Literal[
        "Error", "TypeError", "ReferenceError", "SyntaxError", "RangeError", "Other"
    ]


@router.post("/client-errors", status_code=204)
def client_error(body: BrowserError, access: Workspace):
    if not settings.sentry_dsn:
        return
    now = monotonic()
    with _recent_lock:
        while _recent and next(iter(_recent.values())) <= now - 60:
            _recent.popitem(last=False)
        if access.user_id in _recent or len(_recent) >= 2000:
            return
        _recent[access.user_id] = now
    sentry_sdk.capture_event(
        {
            "message": f"Browser {body.kind}: {body.name}",
            "level": "error",
            "tags": {"component": "browser", "error_name": body.name},
        }
    )
