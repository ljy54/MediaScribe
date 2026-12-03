import re
from collections.abc import Iterator
from pathlib import Path

from fastapi.responses import FileResponse, Response, StreamingResponse

SINGLE_RANGE = re.compile(r"bytes=([0-9]{0,20})-([0-9]{0,20})", re.I)


def _range_bytes(path: Path, start: int, length: int) -> Iterator[bytes]:
    with path.open("rb") as file:
        file.seek(start)
        remaining = length
        while remaining:
            data = file.read(min(64 * 1024, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data


def media_response(
    path: Path,
    filename: str,
    media_type: str,
    range_header: str | None,
    if_range: str | None,
) -> Response:
    stat = path.stat()
    full = FileResponse(
        path,
        media_type=media_type,
        filename=filename,
        stat_result=stat,
        content_disposition_type="inline",
        headers={"Accept-Ranges": "bytes"},
    )
    requested = SINGLE_RANGE.fullmatch(range_header.strip()) if range_header else None
    if (
        not requested
        or not any(requested.groups())
        or (
            if_range
            and if_range not in {full.headers["etag"], full.headers["last-modified"]}
        )
    ):
        return full
    size = stat.st_size
    first, last = requested.groups()
    if first:
        start, end = int(first), min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(0, size - int(last)), size - 1
    if start > end or start >= size:
        return Response(
            status_code=416,
            headers={"Accept-Ranges": "bytes", "Content-Range": f"bytes */{size}"},
        )
    length = end - start + 1
    headers = dict(full.headers)
    headers["content-range"] = f"bytes {start}-{end}/{size}"
    headers["content-length"] = str(length)
    return StreamingResponse(
        _range_bytes(path, start, length), status_code=206, headers=headers
    )
