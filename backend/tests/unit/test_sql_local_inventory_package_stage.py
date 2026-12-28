"""SQL package staging: unique (inventory_id, export_id) is replay, not a generic swallow."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock

import pyodbc
import pytest

from src.domain.local_inventory_package.entities import LocalInventoryPackage
from src.domain.local_inventory_package.errors import (
    PACKAGE_EXPORT_CONFLICT,
    LocalInventoryPackageImportError,
)
from src.infrastructure.repositories import sql_local_inventory_package_repository as pkg_mod
from src.infrastructure.repositories.sql_local_inventory_package_repository import (
    SqlLocalInventoryPackageRepository,
)

NOW = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)


def _package(
    *,
    package_id: str = "pkg-1",
    checksum: str | None = "abc",
    csv_checksum: str = "csv-1",
) -> LocalInventoryPackage:
    return LocalInventoryPackage(
        id=package_id,
        inventory_id="inventory-1",
        export_id="export-1",
        csv_import_id="csv-1",
        package_kind="DINAMIC_LOCAL_AISLE_EXPORT",
        package_version=2,
        status="PREVIEWED",
        package_checksum_sha256=checksum,
        csv_checksum_sha256=csv_checksum,
        expected_photo_count=0,
        included_photo_count=0,
        aisle_id="aisle-1",
        capture_session_id="session-1",
        freeze_id=None,
        staging_dir="/tmp/pkg",
        created_at=NOW,
        updated_at=NOW,
    )


@contextmanager
def _fake_cursor(*_args, **_kwargs):
    yield Mock()


def test_stage_rehydrates_on_inventory_export_unique(monkeypatch) -> None:
    existing = _package(package_id="pkg-existing")
    incoming = _package(package_id="pkg-new")
    lookups = {"n": 0}
    repo = SqlLocalInventoryPackageRepository(Mock(), csv_import_repo=Mock())

    def get_by_export_id(*, inventory_id: str, export_id: str) -> LocalInventoryPackage | None:
        lookups["n"] += 1
        if lookups["n"] == 1:
            return None
        return existing

    def persist(_cur, _record) -> None:
        raise pyodbc.IntegrityError(
            "23000",
            "[23000] Violation of UNIQUE KEY constraint "
            "'UX_local_inventory_packages_inventory_export'.",
        )

    monkeypatch.setattr(repo, "get_by_export_id", get_by_export_id)
    monkeypatch.setattr(repo, "_persist", persist)
    monkeypatch.setattr(pkg_mod, "sql_repository_cursor", _fake_cursor)

    result = repo.stage_or_get_existing(incoming)
    assert result.id == "pkg-existing"
    assert lookups["n"] == 2


def test_stage_unique_collision_with_different_checksum_conflicts(monkeypatch) -> None:
    existing = _package(package_id="pkg-existing", checksum="aaa")
    incoming = _package(package_id="pkg-new", checksum="bbb")
    lookups = {"n": 0}
    repo = SqlLocalInventoryPackageRepository(Mock(), csv_import_repo=Mock())

    def get_by_export_id(*, inventory_id: str, export_id: str) -> LocalInventoryPackage | None:
        lookups["n"] += 1
        if lookups["n"] == 1:
            return None
        return existing

    def persist(_cur, _record) -> None:
        raise pyodbc.IntegrityError(
            "23000",
            "[23000] Violation of UNIQUE KEY constraint "
            "'UX_local_inventory_packages_inventory_export'.",
        )

    monkeypatch.setattr(repo, "get_by_export_id", get_by_export_id)
    monkeypatch.setattr(repo, "_persist", persist)
    monkeypatch.setattr(pkg_mod, "sql_repository_cursor", _fake_cursor)

    with pytest.raises(LocalInventoryPackageImportError) as exc:
        repo.stage_or_get_existing(incoming)
    assert exc.value.code == PACKAGE_EXPORT_CONFLICT


def test_stage_does_not_swallow_unrelated_integrity_error(monkeypatch) -> None:
    incoming = _package()
    repo = SqlLocalInventoryPackageRepository(Mock(), csv_import_repo=Mock())
    monkeypatch.setattr(repo, "get_by_export_id", lambda **_kwargs: None)

    def persist(_cur, _record) -> None:
        raise pyodbc.IntegrityError(
            "23000",
            "[23000] Violation of UNIQUE KEY constraint "
            "'UX_local_inventory_package_raw_events_inv_export_event'.",
        )

    monkeypatch.setattr(repo, "_persist", persist)
    monkeypatch.setattr(pkg_mod, "sql_repository_cursor", _fake_cursor)

    with pytest.raises(pyodbc.IntegrityError):
        repo.stage_or_get_existing(incoming)


def test_persist_refuses_raw_events_without_jsonl_bytes() -> None:
    record = replace(_package(), raw_events=(Mock(),), raw_events_jsonl=b"")
    repo = SqlLocalInventoryPackageRepository(Mock(), csv_import_repo=Mock())
    with pytest.raises(LocalInventoryPackageImportError) as exc:
        repo._persist(Mock(), record)
    assert exc.value.code == "PACKAGE_RAW_EVENTS_MISSING"
