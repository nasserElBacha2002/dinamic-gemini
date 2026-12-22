from __future__ import annotations

import asyncio
import hashlib
import os
from dataclasses import replace
from pathlib import Path
from time import time
from unittest.mock import Mock

import pytest
from starlette.requests import Request

from src.api.errors.structured_api_http import StructuredApiHttpError
from src.api.routes.v3 import local_inventory_packages as routes
from src.api.routes.v3.local_inventory_package_uploads import (
    CHUNK_BYTES,
    TTL_SECONDS,
    assembled_upload,
    complete_upload,
    open_upload,
    read_receipt,
)
from src.application.dto.access_principal import AccessPrincipal
from tests.unit.local_inventory_package.test_package_confirm_transaction_boundary import (
    _seed_previewed,
)

ACTOR = AccessPrincipal("actor", "client", frozenset(), False)


@pytest.fixture
def upload_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(routes, "_upload_configuration", lambda: (tmp_path, CHUNK_BYTES * 2))
    return tmp_path


def _init(content: bytes, sha256: str | None = None) -> str:
    return routes.init_local_inventory_package_upload(
        "inventory",
        routes.InitPackageUploadRequest(
            size_bytes=len(content),
            sha256=sha256 or hashlib.sha256(content).hexdigest(),
            filename="../../packet.zip",
        ),
        ACTOR,
    ).upload_id


def _chunk(upload_id: str, index: int, content: bytes) -> dict[str, int]:
    async def receive():
        return {"type": "http.request", "body": content, "more_body": False}

    return asyncio.run(
        routes.put_local_inventory_package_chunk(
            "inventory", upload_id, index, Request({"type": "http"}, receive), ACTOR
        )
    )


def test_chunks_reassemble_out_of_order_and_retry_is_idempotent(upload_root: Path) -> None:
    first = b"a" * CHUNK_BYTES
    last = b"last"
    upload_id = _init(first + last)
    assert _chunk(upload_id, 1, last) == {"index": 1, "size_bytes": 4}
    assert _chunk(upload_id, 1, last) == {"index": 1, "size_bytes": 4}
    with pytest.raises(StructuredApiHttpError, match="different bytes"):
        _chunk(upload_id, 1, b"oops")
    with open_upload(upload_root, "inventory", ACTOR, upload_id) as session:
        with pytest.raises(StructuredApiHttpError, match="missing"):
            assembled_upload(*session)
    _chunk(upload_id, 0, first)
    with open_upload(upload_root, "inventory", ACTOR, upload_id) as session:
        assert assembled_upload(*session).read_bytes() == first + last


def test_upload_size_checksum_scope_and_ttl(upload_root: Path) -> None:
    upload_id = _init(b"data", sha256="0" * 64)
    with pytest.raises(StructuredApiHttpError, match="exceeds its expected size"):
        _chunk(upload_id, 0, b"oversized")
    with pytest.raises(StructuredApiHttpError, match="out of range"):
        _chunk(upload_id, -1, b"data")
    _chunk(upload_id, 0, b"data")
    with open_upload(upload_root, "inventory", ACTOR, upload_id) as session:
        with pytest.raises(StructuredApiHttpError, match="SHA-256"):
            assembled_upload(*session)
        with pytest.raises(StructuredApiHttpError, match="busy"):
            _chunk(upload_id, 0, b"data")
    for inventory, session_id in [("inventory", "../metadata"), ("another", upload_id)]:
        with (
            pytest.raises(StructuredApiHttpError, match="not found"),
            open_upload(upload_root, inventory, ACTOR, session_id),
        ):
            pytest.fail("unexpected upload access")
    expired = time() - TTL_SECONDS - 1
    os.utime(upload_root / upload_id, (expired, expired))
    current_id = _init(b"fresh")
    assert not (upload_root / upload_id).exists()
    assert (upload_root / current_id).is_dir()


def test_completed_upload_drops_payload_and_still_accepts_identical_retries(
    upload_root: Path,
) -> None:
    data = b"complete"
    upload_id = _init(data)
    _chunk(upload_id, 0, data)
    with open_upload(upload_root, "inventory", ACTOR, upload_id) as session:
        assembled = assembled_upload(*session)
        directory, size, _ = session
        complete_upload(directory, package_id="pkg", size=size)
        assert not assembled.exists()
        assert not (directory / "0.chunk").exists()
        receipt = read_receipt(directory)
        assert receipt is not None and receipt.package_id == "pkg"
    assert _chunk(upload_id, 0, data) == {"index": 0, "size_bytes": len(data)}
    with pytest.raises(StructuredApiHttpError, match="different bytes"):
        _chunk(upload_id, 0, b"conflict")


def test_complete_uses_preview_once_and_replays_current_package(
    upload_root: Path, tmp_path: Path,
) -> None:
    package, *_ = _seed_previewed(tmp_path / "package-staging")
    data = b"preview bytes"

    def preview(*, inventory_id, content):
        assert inventory_id == "inventory"
        assert not isinstance(content, bytes)
        assert content.read() == data
        return package

    upload_id = _init(data)
    _chunk(upload_id, 0, data)
    use_case = Mock()
    use_case.execute.side_effect = preview
    get_package = Mock()
    get_package.execute.return_value = replace(package, status="CONFIRMED")
    initial = routes.complete_local_inventory_package_upload(
        "inventory", upload_id, ACTOR, use_case, get_package,
    )
    replay = routes.complete_local_inventory_package_upload(
        "inventory", upload_id, ACTOR, use_case, get_package,
    )
    assert initial.status == "PREVIEWED"
    assert replay.status == "CONFIRMED"
    assert initial.package_id == replay.package_id == package.id
    use_case.execute.assert_called_once()
    get_package.execute.assert_called_once_with(inventory_id="inventory", package_id=package.id)
