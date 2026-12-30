"""Persist recognition snapshots keyed by bundle_revision for capture-session restore."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

from config.models import RecognitionSnapshot, SnapshotValidationError
from durable_io import fsync_directory

LOGGER = logging.getLogger(__name__)


class SnapshotRevisionArchiveConflict(RuntimeError):
    """The same revision key already maps to different snapshot contents."""


class SnapshotRevisionArchive:
    def __init__(self, directory: Path) -> None:
        self._directory = directory

    @property
    def directory(self) -> Path:
        return self._directory

    @staticmethod
    def revision_digest(bundle_revision: str) -> str:
        return hashlib.sha256(bundle_revision.encode("utf-8")).hexdigest()

    def _path_for(self, bundle_revision: str) -> Path:
        return self._directory / f"{self.revision_digest(bundle_revision)}.json"

    def remember(self, snapshot: RecognitionSnapshot) -> None:
        revision = (snapshot.bundle_revision or "").strip()
        if not revision:
            return
        target = self._path_for(revision)
        payload = json.dumps(
            snapshot.as_dict(),
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        if target.is_file():
            try:
                existing_raw = target.read_text(encoding="utf-8")
            except OSError as exc:
                LOGGER.warning(
                    "cannot read existing recognition revision archive %s: %s",
                    target,
                    exc,
                )
                return
            if existing_raw != payload:
                raise SnapshotRevisionArchiveConflict(
                    f"bundle_revision {revision!r} already archived with different content"
                )
            return
        self._directory.mkdir(parents=True, exist_ok=True)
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