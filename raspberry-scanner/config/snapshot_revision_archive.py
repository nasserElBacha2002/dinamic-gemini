"""Persist recognition snapshots keyed by bundle_revision for capture-session restore."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from config.models import RecognitionSnapshot, SnapshotValidationError
from durable_io import fsync_directory


class SnapshotRevisionArchive:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory

    def _path_for(self, bundle_revision: str) -> Path:
        safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in bundle_revision)
        return self._directory / f"{safe}.json"

    def remember(self, snapshot: RecognitionSnapshot) -> None:
        revision = (snapshot.bundle_revision or "").strip()
        if not revision:
            return
        target = self._path_for(revision)
        if target.is_file():
            return
        self._directory.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(
            snapshot.as_dict(),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        fd, temp_name = tempfile.mkstemp(
            prefix=f".{target.name}.",
            dir=self._directory,
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_path, target)
            fsync_directory(self._directory)
        finally:
            try:
                temp_path.unlink()
            except FileNotFoundError:
                pass

    def load(self, bundle_revision: str) -> RecognitionSnapshot | None:
        wanted = (bundle_revision or "").strip()
        if not wanted:
            return None
        path = self._path_for(wanted)
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            return None
        try:
            return RecognitionSnapshot.from_dict(data)
        except SnapshotValidationError:
            return None


def default_revision_archive_directory(snapshot_path: Path) -> Path:
    return snapshot_path.parent / "recognition-revisions"