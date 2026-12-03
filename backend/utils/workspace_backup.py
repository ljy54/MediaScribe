"""Package the offline MediaScribe SQLite database and file storage."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from app.config import settings

FORMAT = "mediascribe-workspace-v1"
DATABASE = "db.sqlite3"
MANIFEST = "manifest.json"
MEDIA_DIRS = {"assets", "audio", "jobs", "exports", "models"}
PATH_COLUMNS = (
    ("media_assets", "storage_path"),
    ("jobs", "audio_path"),
    ("meetingchunk", "path"),
    ("subtitles", "storage_path"),
    ("exports", "storage_path"),
)
BLOCK = 1024 * 1024


def _copy_and_measure(reader, writer) -> dict:
    digest = hashlib.sha256()
    size = 0
    while block := reader.read(BLOCK):
        writer.write(block)
        digest.update(block)
        size += len(block)
    return {"size": size, "sha256": digest.hexdigest()}


def _verify_database(db: sqlite3.Connection) -> None:
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
        raise ValueError("Database integrity check failed.")
    if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
        raise ValueError("Database foreign key check failed.")


def _snapshot(db_path: Path, target: Path) -> None:
    if not db_path.is_file():
        raise ValueError("Database file does not exist.")
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(target)) as destination:
            source.backup(destination)
            destination.execute("PRAGMA journal_mode=DELETE")
            _verify_database(destination)


def create(data_dir: Path, db_path: Path, archive: Path) -> dict:
    root, archive = data_dir.resolve(strict=True), archive.absolute()
    if archive.resolve().is_relative_to(root):
        raise ValueError("Choose an archive outside the workspace data directory.")
    if not db_path.resolve(strict=True).is_relative_to(root):
        raise ValueError("The database must be inside the workspace data directory.")
    manifest = {
        "format": FORMAT,
        "created_at": datetime.now(UTC).isoformat(),
        "source_root": str(root),
        "source_os": os.name,
        "files": {},
    }
    with TemporaryDirectory(
        prefix=".mediascribe-backup-", dir=archive.parent
    ) as scratch:
        scratch_path = Path(scratch)
        snapshot = scratch_path / DATABASE
        _snapshot(db_path.resolve(strict=True), snapshot)
        plan = {DATABASE: snapshot}
        for directory in sorted(MEDIA_DIRS):
            candidates = root / directory
            if candidates.is_symlink():
                raise ValueError(
                    f"Linked media directory is outside backup scope: {directory}"
                )
            for media in sorted(candidates.rglob("*")):
                if media.is_symlink() or not media.resolve().is_relative_to(candidates):
                    raise ValueError(
                        f"Linked media entries are outside backup scope: {directory}"
                    )
                if media.is_file():
                    plan[media.relative_to(root).as_posix()] = media

        temporary = scratch_path / "workspace.zip"
        with ZipFile(temporary, "w", compression=ZIP_STORED, allowZip64=True) as bundle:
            for name, file_path in plan.items():
                with (
                    file_path.open("rb") as reader,
                    bundle.open(name, "w", force_zip64=True) as writer,
                ):
                    manifest["files"][name] = _copy_and_measure(reader, writer)
            bundle.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False))
        temporary.chmod(0o600)
        # Windows rename is no-clobber; POSIX rename would replace an existing archive.
        if os.name == "nt":
            temporary.rename(archive)
        else:
            os.link(temporary, archive)
    return {"archive": str(archive), "files": len(manifest["files"])}


def _published_path(name: str) -> PurePosixPath:
    segments = name.split("/")
    if any(
        not part
        or part.endswith((" ", "."))
        or ":" in part
        or "\\" in part
        or re.fullmatch(
            r"(con|prn|aux|nul|com[1-9]|lpt[1-9])", part.split(".", 1)[0], re.I
        )
        for part in segments
    ):
        raise ValueError("Backup contains an invalid file path.")
    path = PurePosixPath(name)
    if name != DATABASE and (len(segments) < 2 or segments[0] not in MEDIA_DIRS):
        raise ValueError("Backup contains a file outside the workspace layout.")
    return path


def _unpack(archive: Path, target: Path) -> dict:
    with ZipFile(archive, "r") as bundle:
        names = bundle.namelist()
        if names.count(MANIFEST) != 1:
            raise ValueError("Backup manifest is missing or duplicated.")
        manifest = json.loads(bundle.read(MANIFEST))
        if manifest.get("format") != FORMAT:
            raise ValueError("Unsupported workspace backup version.")
        files = manifest["files"]
        if (
            DATABASE not in files
            or len(names) != len(set(names))
            or set(names) != set(files) | {MANIFEST}
        ):
            raise ValueError("Backup inventory differs from its manifest.")

        for name, expected in files.items():
            path = _published_path(name)
            output = target.joinpath(*path.parts)
            if (
                not output.resolve().is_relative_to(target.resolve())
                or bundle.getinfo(name).file_size != expected["size"]
            ):
                raise ValueError("Backup file path or size differs from its inventory.")
            output.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(name) as reader, output.open("xb") as writer:
                actual = _copy_and_measure(reader, writer)
            if actual != expected:
                raise ValueError(f"Backup file checksum failed: {name}")
    return manifest


def _rebase_paths(db: sqlite3.Connection, manifest: dict, runtime_root: str) -> None:
    source_type = PureWindowsPath if manifest["source_os"] == "nt" else PurePosixPath
    source_root = source_type(manifest["source_root"])
    runtime_type = (
        PureWindowsPath
        if PureWindowsPath(runtime_root).is_absolute()
        else PurePosixPath
    )
    target_root = runtime_type(runtime_root)
    if not target_root.is_absolute():
        raise ValueError("The runtime path must be absolute.")
    for table, column in PATH_COLUMNS:
        for rowid, value in db.execute(
            f'SELECT rowid, "{column}" FROM "{table}" WHERE "{column}" IS NOT NULL'
        ).fetchall():
            if not value:
                continue
            source_path = source_type(value)
            try:
                relative = (
                    source_path.relative_to(source_root)
                    if source_path.is_absolute()
                    else source_path
                )
                safe = _published_path(relative.as_posix())
            except ValueError as error:
                raise ValueError(
                    f"{table}.{column} has a path outside the backup layout."
                ) from error
            db.execute(
                f'UPDATE "{table}" SET "{column}"=? WHERE rowid=?',
                (str(target_root.joinpath(*safe.parts)), rowid),
            )


def restore(archive: Path, target: Path, runtime_root: str | None = None) -> dict:
    target = target.absolute()
    if target.exists() or target.is_symlink():
        raise ValueError("Restore requires a new target directory.")
    with TemporaryDirectory(
        prefix=".mediascribe-restore-", dir=target.parent
    ) as scratch:
        staging = Path(scratch) / "data"
        staging.mkdir()
        manifest = _unpack(archive, staging)
        with closing(sqlite3.connect(staging / DATABASE)) as db:
            _verify_database(db)
            with db:
                _rebase_paths(db, manifest, runtime_root or str(target.resolve()))
            _verify_database(db)
        if target.exists() or target.is_symlink():
            raise ValueError("The target directory was created during restore.")
        staging.rename(target)
    return {"target": str(target), "files": len(manifest["files"]), "integrity": "ok"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser(
        "create", help="Create an archive while the API and worker are stopped."
    )
    backup.add_argument("archive", type=Path)
    restore_command = commands.add_parser(
        "restore", help="Verify and extract into a new directory."
    )
    restore_command.add_argument("archive", type=Path)
    restore_command.add_argument("target", type=Path)
    restore_command.add_argument(
        "--runtime-root", help="Absolute data path as seen by the running service."
    )
    args = parser.parse_args()
    if args.command == "create":
        if settings.database_url:
            parser.error("Use the MySQL backup procedure in docs/mysql-migration.md.")
        result = create(settings.data_dir, settings.db_path, args.archive)
    else:
        result = restore(args.archive, args.target, args.runtime_root)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
