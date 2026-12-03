import time
from uuid import UUID

LEGACY_TEAM_ID = UUID(int=1)


def now_ms() -> int:
    return time.time_ns() // 1_000_000
