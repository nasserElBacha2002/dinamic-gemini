"""Disk-backed chunk sessions for local inventory ZIPs."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from time import time
from uuid import uuid4

from pydantic import BaseModel

from src.api.errors.structured_api_http import StructuredApiHttpError
from src.application.dto.access_principal import AccessPrincipal

CHUNK_BYTES = 5 * 1024 * 1024
TTL_SECONDS = 24 * 60 * 60


def upload_error(status: int, code: str, detail: str) -> StructuredApiHttpError:
    return StructuredApiHttpError(status, error_code=f"PACKAGE_UPLOAD_{code}", detail=detail)


@contextmanager
def _lock(directory: Path) -> Iterator[None]:
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError as exc:
        raise upload_error(404, "NOT_FOUND", "Upload not found") from exc
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise upload_error(409, "BUSY", "Upload is busy") from exc
        if not directory.is_dir():
            raise upload_error(404, "NOT_FOUND", "Upload not found")
        yield
    finally:
        os.close(fd)


def _purge(root: Path) -> None:
    cutoff = time() - TTL_SECONDS
    for directory in root.iterdir():
        if (
            not re.fullmatch(r"[0-9a-f]{32}", directory.name)
            or directory.is_symlink()
            or not directory.is_dir()
        ):
            continue
        try:
            with _lock(directory):
                if directory.stat().st_mtime < cutoff:
                    shutil.rmtree(directory)
        except (FileNotFoundError, StructuredApiHttpError):
            continue


def init_upload(
    root: Path,
    inventory_id: str,
    principal: AccessPrincipal,
    *,
    size: int,
    sha256: str,
    filename: str,
) -> str:
    root.mkdir(parents=True, exist_ok=True)
    _purge(root)
    upload_id = uuid4().hex
    directory = root / upload_id
    directory.mkdir(mode=0o700)
    (directory / "metadata.json").write_text(
        json.dumps({
            "inventory_id": inventory_id,
            "actor_id": principal.actor_id,
            "client_id": principal.client_id,
            "size": size,
            "sha256": sha256,
            "filename": filename,
        }),
        encoding="utf-8",
    )
    return upload_id


@contextmanager
def open_upload(
    root: Path, inventory_id: str, principal: AccessPrincipal, upload_id: str,
) -> Iterator[tuple[Path, int, str]]:
    if not re.fullmatch(r"[0-9a-f]{32}", upload_id):
        raise upload_error(404, "NOT_FOUND", "Upload not found")
    directory = root / upload_id
    with _lock(directory):
        metadata = json.loads((directory / "metadata.json").read_text(encoding="utf-8"))
        if (
            metadata["inventory_id"] != inventory_id
            or metadata["actor_id"] != principal.actor_id
            or metadata["client_id"] != principal.client_id
            or time() - directory.stat().st_mtime >= TTL_SECONDS
        ):
            raise upload_error(404, "NOT_FOUND", "Upload not found")
        yield directory, int(metadata["size"]), str(metadata["sha256"])
        os.utime(directory)


class UploadReceipt(BaseModel):
    package_id: str
    chunk_hashes: list[str]


def read_receipt(directory: Path) -> UploadReceipt | None:
    path = directory / "complete.json"
    if not path.is_file():
        return None
    return UploadReceipt.model_validate_json(path.read_text(encoding="utf-8"))


def complete_upload(directory: Path, *, package_id: str, size: int) -> None:
    count = (size + CHUNK_BYTES - 1) // CHUNK_BYTES
    parts = [directory / f"{index}.chunk" for index in range(count)]
    hashes = []
    for part in parts:
        with part.open("rb") as source:
            hashes.append(hashlib.file_digest(source, "sha256").hexdigest())
    receipt = UploadReceipt(package_id=package_id, chunk_hashes=hashes)
    temporary = directory / "complete.tmp"
    temporary.write_text(receipt.model_dump_json(), encoding="utf-8")
    temporary.replace(directory / "complete.json")
    for path in [*parts, directory / "package.zip"]:
        path.unlink(missing_ok=True)


def assembled_upload(directory: Path, size: int, sha256: str) -> Path:
    assembled = directory / "package.zip"
    if assembled.exists():
        return assembled
    count = (size + CHUNK_BYTES - 1) // CHUNK_BYTES
    parts = [directory / f"{index}.chunk" for index in range(count)]
    if any(not part.is_file() for part in parts):
        raise upload_error(409, "INCOMPLETE", "Upload is missing one or more chunks")

    digest = hashlib.sha256()
    temporary = directory / "package.tmp"
    try:
        with temporary.open("wb") as output:
            for part in parts:
                with part.open("rb") as source:
                    while block := source.read(1024 * 1024):
                        digest.update(block)
                        output.write(block)
        if temporary.stat().st_size != size or digest.hexdigest() != sha256:
            raise upload_error(422, "CHECKSUM_MISMATCH", "ZIP size or SHA-256 does not match")
        temporary.replace(assembled)
    finally:
        temporary.unlink(missing_ok=True)
    return assembled
