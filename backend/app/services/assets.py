from hashlib import sha256
from pathlib import Path
from typing import BinaryIO
from uuid import UUID, uuid4

from ..config import settings
from ..db.jobs import MediaAsset
from .job_state import JobError

READ_SIZE = 1024 * 1024
MEDIA_SUFFIXES = {
    ".aac",
    ".aif",
    ".aiff",
    ".amr",
    ".flac",
    ".m4a",
    ".mp3",
    ".mp4",
    ".oga",
    ".ogg",
    ".opus",
    ".wav",
    ".webm",
    ".wma",
}


def meeting_directory(meeting_id: UUID) -> Path:
    return settings.data_dir.resolve() / "audio" / str(meeting_id)


def store_upload(
    file: BinaryIO, filename: str | None, meeting_id: UUID | None = None
) -> MediaAsset:
    name = (filename or "upload").replace("\\", "/").rsplit("/", 1)[-1][:255]
    suffix = Path(name).suffix.lower()
    asset_id = uuid4()
    root = (
        meeting_directory(meeting_id)
        if meeting_id
        else settings.data_dir.resolve() / "assets"
    )
    path = (
        root
        / str(asset_id)
        / ("source" + (suffix if suffix in MEDIA_SUFFIXES else ".media"))
    )
    path.parent.mkdir(parents=True, exist_ok=False)
    size = 0
    digest = sha256()
    try:
        with path.open("xb") as output:
            while block := file.read(READ_SIZE):
                size += len(block)
                if size > settings.max_upload_bytes:
                    raise JobError(
                        "ERR_MEDIA_TOO_LARGE", "The file exceeds the upload limit."
                    )
                digest.update(block)
                output.write(block)
        if size == 0:
            raise JobError("ERR_MEDIA_EMPTY", "The uploaded file is empty.")
    except BaseException:
        path.unlink(missing_ok=True)
        path.parent.rmdir()
        raise
    return MediaAsset(
        id=asset_id,
        meeting_id=meeting_id,
        filename=name,
        storage_path=str(path),
        size_bytes=size,
        sha256=digest.hexdigest(),
    )


def discard_upload(asset: MediaAsset) -> None:
    path = Path(asset.storage_path)
    path.unlink(missing_ok=True)
    path.parent.rmdir()


def job_workspace(job_id: UUID, meeting_id: UUID | None) -> Path:
    if meeting_id:
        return meeting_directory(meeting_id) / str(job_id)
    return settings.data_dir.resolve() / "jobs" / str(job_id)
