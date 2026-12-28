"""SQL Server repository for local inventory ZIP packages."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone

import pyodbc

from src.application.ports.local_csv_import_repository import LocalCsvImportRepository
from src.application.ports.local_inventory_package_repository import (
    PackageConfirmEvidenceStager,
    PackageConfirmProductiveApplier,
)
from src.application.ports.sql_cursor import SqlCursorLike
from src.domain.local_csv_import.entities import (
    LocalCsvImport,
    LocalCsvImportRow,
    LocalCsvProductiveResult,
)
from src.domain.local_csv_import.errors import (
    CONFLICT_POLICIES,
    LOCAL_CSV_LEASE_LOST,
    LocalCsvImportError,
)
from src.domain.local_inventory_package.entities import (
    LocalInventoryPackage,
    LocalInventoryPackagePhoto,
    LocalInventoryPackageRawEvent,
    package_replay_identity,
)
from src.domain.local_inventory_package.errors import (
    PACKAGE_EXPORT_CONFLICT,
    PACKAGE_NOT_FOUND,
    LocalInventoryPackageImportError,
)
from src.infrastructure.database.sql_batch import (
    chunked,
    cursor_executemany,
)
from src.infrastructure.database.sql_inventory_write_policy import (
    default_require_inventory_writable_on_cursor,
)
from src.infrastructure.database.sql_transaction import sql_repository_cursor
from src.observability.package_confirm import log_confirm_stage

logger = logging.getLogger(__name__)

_PACKAGE_EXPORT_UNIQUE = "ux_local_inventory_packages_inventory_export"


def _is_package_export_unique_violation(exc: pyodbc.IntegrityError) -> bool:
    return _PACKAGE_EXPORT_UNIQUE in str(exc).lower()


def _jsonl_param(data: bytes) -> str | None:
    if not data:
        return None
    return data.decode("utf-8")


def _jsonl_from_db(value: object) -> bytes:
    if value is None:
        return b""
    if isinstance(value, bytes):
        return value
    if isinstance(value, memoryview):
        return value.tobytes()
    if isinstance(value, bytearray):
        return bytes(value)
    return str(value).encode("utf-8")


def _assert_same_package_content(
    existing: LocalInventoryPackage, record: LocalInventoryPackage
) -> None:
    if package_replay_identity(
        existing.package_checksum_sha256, existing.csv_checksum_sha256
    ) != package_replay_identity(
        record.package_checksum_sha256, record.csv_checksum_sha256
    ):
        raise LocalInventoryPackageImportError(
            PACKAGE_EXPORT_CONFLICT,
            "export_id already exists with different package content",
        )


def _utc(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)


def _photo_from_db(row: object) -> LocalInventoryPackagePhoto:
    return LocalInventoryPackagePhoto(
        id=str(getattr(row, "id")),
        package_id=str(getattr(row, "package_id")),
        capture_photo_id=str(getattr(row, "capture_photo_id")),
        client_file_id=str(getattr(row, "client_file_id")),
        sequence_number=(
            int(getattr(row, "sequence_number"))
            if getattr(row, "sequence_number", None) is not None
            else None
        ),
        file_name=str(getattr(row, "file_name")),
        mime_type=str(getattr(row, "mime_type")),
        size_bytes=int(getattr(row, "size_bytes")),
        sha256=str(getattr(row, "sha256")),
        width=int(getattr(row, "width")) if getattr(row, "width", None) is not None else None,
        height=int(getattr(row, "height")) if getattr(row, "height", None) is not None else None,
        asset_variant=str(getattr(row, "asset_variant")),
        staging_path=str(getattr(row, "staging_path")),
        source_asset_id=(
            str(getattr(row, "source_asset_id"))
            if getattr(row, "source_asset_id", None) is not None
            else None
        ),
    )


def _raw_event_from_db(row: object) -> LocalInventoryPackageRawEvent:
    accepted_raw = getattr(row, "accepted", None)
    return LocalInventoryPackageRawEvent(
        id=str(getattr(row, "id")),
        package_id=str(getattr(row, "package_id")),
        inventory_id=str(getattr(row, "inventory_id")),
        export_id=str(getattr(row, "export_id")),
        capture_session_id=str(getattr(row, "capture_session_id")),
        event_id=str(getattr(row, "event_id")),
        sequence=int(getattr(row, "sequence")),
        scanner_sequence=(
            int(getattr(row, "scanner_sequence"))
            if getattr(row, "scanner_sequence", None) is not None
            else None
        ),
        received_at_utc=str(getattr(row, "received_at_utc") or ""),
        record_type=str(getattr(row, "record_type")),
        payload_bytes_b64=str(getattr(row, "payload_bytes_b64") or ""),
        payload_text=(
            str(getattr(row, "payload_text"))
            if getattr(row, "payload_text", None) is not None
            else None
        ),
        payload_utf8_valid=bool(getattr(row, "payload_utf8_valid")),
        payload_sha256=str(getattr(row, "payload_sha256") or ""),
        transport_kind=(
            str(getattr(row, "transport_kind"))
            if getattr(row, "transport_kind", None) is not None
            else None
        ),
        transport_detail=(
            str(getattr(row, "transport_detail"))
            if getattr(row, "transport_detail", None) is not None
            else None
        ),
        classification=(
            str(getattr(row, "classification"))
            if getattr(row, "classification", None) is not None
            else None
        ),
        accepted=bool(accepted_raw) if accepted_raw is not None else None,
        capture_photo_id=(
            str(getattr(row, "capture_photo_id"))
            if getattr(row, "capture_photo_id", None) is not None
            else None
        ),
        photo_status=str(getattr(row, "photo_status") or "ABSENT"),
        recognition_error=(
            str(getattr(row, "recognition_error"))
            if getattr(row, "recognition_error", None) is not None
            else None
        ),
        original_json=str(getattr(row, "original_json") or ""),
    )


def _package_from_db(
    row: object,
    photos: tuple[LocalInventoryPackagePhoto, ...],
    raw_events: tuple[LocalInventoryPackageRawEvent, ...] = (),
) -> LocalInventoryPackage:
    return LocalInventoryPackage(
        id=str(getattr(row, "id")),
        inventory_id=str(getattr(row, "inventory_id")),
        export_id=str(getattr(row, "export_id")),
        csv_import_id=str(getattr(row, "csv_import_id")),
        package_kind=str(getattr(row, "package_kind")),
        package_version=int(getattr(row, "package_version")),
        status=str(getattr(row, "status")),
        package_checksum_sha256=(
            str(getattr(row, "package_checksum_sha256"))
            if getattr(row, "package_checksum_sha256", None) is not None
            else None
        ),
        csv_checksum_sha256=str(getattr(row, "csv_checksum_sha256")),
        expected_photo_count=int(getattr(row, "expected_photo_count")),
        included_photo_count=int(getattr(row, "included_photo_count")),
        aisle_id=(
            str(getattr(row, "aisle_id")) if getattr(row, "aisle_id", None) is not None else None
        ),
        capture_session_id=(
            str(getattr(row, "capture_session_id"))
            if getattr(row, "capture_session_id", None) is not None
            else None
        ),
        freeze_id=(
            str(getattr(row, "freeze_id")) if getattr(row, "freeze_id", None) is not None else None
        ),
        staging_dir=str(getattr(row, "staging_dir")),
        created_at=_utc(getattr(row, "created_at")),
        updated_at=_utc(getattr(row, "updated_at")),
        confirmed_at=(
            _utc(getattr(row, "confirmed_at"))
            if getattr(row, "confirmed_at", None) is not None
            else None
        ),
        confirmed_by_user_id=(
            str(getattr(row, "confirmed_by_user_id"))
            if getattr(row, "confirmed_by_user_id", None) is not None
            else None
        ),
        photos=photos,
        raw_event_count=int(getattr(row, "raw_event_count", 0) or 0),
        raw_events_checksum_sha256=(
            str(getattr(row, "raw_events_checksum_sha256"))
            if getattr(row, "raw_events_checksum_sha256", None) is not None
            else None
        ),
        raw_events_jsonl=_jsonl_from_db(getattr(row, "raw_events_jsonl", None)),
        raw_events=raw_events,
    )


_PKG_COLS = (
    "id, inventory_id, export_id, csv_import_id, package_kind, package_version, status, "
    "package_checksum_sha256, csv_checksum_sha256, expected_photo_count, included_photo_count, "
    "aisle_id, capture_session_id, freeze_id, staging_dir, confirmed_at, confirmed_by_user_id, "
    "materialization_owner, materialization_lease_expires_at, fencing_version, "
    "created_at, updated_at, raw_event_count, raw_events_checksum_sha256, raw_events_jsonl"
)


class SqlLocalInventoryPackageRepository:
    def __init__(
        self, client: object, *, csv_import_repo: LocalCsvImportRepository
    ) -> None:
        self._client = client
        self._csv_import_repo = csv_import_repo

    def get_by_id(self, package_id: str) -> LocalInventoryPackage | None:
        with self._client.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(
                f"SELECT {_PKG_COLS} FROM local_inventory_packages WHERE id = ?",
                (package_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return self._hydrate(cur, row)

    def get_by_export_id(
        self, *, inventory_id: str, export_id: str
    ) -> LocalInventoryPackage | None:
        with self._client.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(
                f"SELECT {_PKG_COLS} FROM local_inventory_packages "
                "WHERE inventory_id = ? AND export_id = ?",
                (inventory_id, export_id),
            )
            row = cur.fetchone()
            if row is None:
                return None
            return self._hydrate(cur, row)

    def stage_or_get_existing(self, record: LocalInventoryPackage) -> LocalInventoryPackage:
        existing = self.get_by_export_id(
            inventory_id=record.inventory_id, export_id=record.export_id
        )
        if existing is not None:
            _assert_same_package_content(existing, record)
            return existing
        try:
            with sql_repository_cursor(self._client) as cur:  # type: ignore[arg-type]
                self._persist(cur, record)
        except pyodbc.IntegrityError as exc:
            if not _is_package_export_unique_violation(exc):
                raise
            existing = self.get_by_export_id(
                inventory_id=record.inventory_id, export_id=record.export_id
            )
            if existing is None:
                raise
            _assert_same_package_content(existing, record)
            return existing
        return self.get_by_id(record.id) or record

    def replace_staged_package(self, record: LocalInventoryPackage) -> LocalInventoryPackage:
        existing = self.get_by_id(record.id)
        if existing is None:
            raise LocalInventoryPackageImportError(
                PACKAGE_NOT_FOUND, "Package not found"
            )
        if existing.status != "PREVIEWED":
            raise LocalInventoryPackageImportError(
                "PACKAGE_INVALID_STATUS",
                f"Package status {existing.status!r} cannot be updated",
            )
        with sql_repository_cursor(self._client) as cur:  # type: ignore[arg-type]
            cur.execute(
                "UPDATE local_inventory_packages SET aisle_id=?, csv_import_id=?, updated_at=? "
                "WHERE id=? AND status='PREVIEWED'",
                (
                    record.aisle_id,
                    record.csv_import_id,
                    record.updated_at,
                    record.id,
                ),
            )
        return self.get_by_id(record.id) or record

    def confirm_package_atomically(
        self,
        *,
        inventory_id: str,
        export_id: str,
        conflict_policy: str,
        confirmed_by_user_id: str | None,
        apply_productive: PackageConfirmProductiveApplier,
        clock_now: Callable[[], datetime],
        owner: str,
        lease_sec: int = 120,
        stage_evidence: PackageConfirmEvidenceStager | None = None,
    ) -> tuple[LocalInventoryPackage, bool]:
        """Confirm package + CSV under one final SQL transaction.

        When ``stage_evidence`` is provided, conflict resolution runs first under a
        short planning lock, evidence is staged outside locks for ``rows_to_import``
        only, then the apply/confirm transaction revalidates under lock.

        Lock order on apply: package → csv import.
        """
        policy = (conflict_policy or "SKIP").strip().upper()
        if policy not in CONFLICT_POLICIES:
            raise LocalInventoryPackageImportError(
                "LOCAL_CSV_CONFLICT_POLICY_INVALID",
                f"conflict_policy must be one of: {', '.join(sorted(CONFLICT_POLICIES))}",
            )
        started = time.perf_counter()

        if stage_evidence is None:
            return self._confirm_single_phase(
                inventory_id=inventory_id,
                export_id=export_id,
                conflict_policy=policy,
                confirmed_by_user_id=confirmed_by_user_id,
                apply_productive=apply_productive,
                clock_now=clock_now,
                owner=owner,
                lease_sec=lease_sec,
                started=started,
            )

        return self._confirm_two_phase(
            inventory_id=inventory_id,
            export_id=export_id,
            conflict_policy=policy,
            confirmed_by_user_id=confirmed_by_user_id,
            apply_productive=apply_productive,
            clock_now=clock_now,
            owner=owner,
            lease_sec=lease_sec,
            stage_evidence=stage_evidence,
            started=started,
        )

    def _confirm_single_phase(
        self,
        *,
        inventory_id: str,
        export_id: str,
        conflict_policy: str,
        confirmed_by_user_id: str | None,
        apply_productive: PackageConfirmProductiveApplier,
        clock_now: Callable[[], datetime],
        owner: str,
        lease_sec: int,
        started: float,
    ) -> tuple[LocalInventoryPackage, bool]:
        with self._client.begin_transaction() as txn:  # type: ignore[attr-defined]
            confirmed, duplicate = self._confirm_under_lock(
                inventory_id=inventory_id,
                export_id=export_id,
                conflict_policy=conflict_policy,
                confirmed_by_user_id=confirmed_by_user_id,
                apply_productive=apply_productive,
                clock_now=clock_now,
                owner=owner,
                lease_sec=lease_sec,
                connection=txn.connection,
            )
            txn.commit()
        self._log_confirm_outcome(
            confirmed=confirmed,
            duplicate=duplicate,
            inventory_id=inventory_id,
            started=started,
        )
        return confirmed, duplicate

    def _confirm_two_phase(
        self,
        *,
        inventory_id: str,
        export_id: str,
        conflict_policy: str,
        confirmed_by_user_id: str | None,
        apply_productive: PackageConfirmProductiveApplier,
        clock_now: Callable[[], datetime],
        owner: str,
        lease_sec: int,
        stage_evidence: PackageConfirmEvidenceStager,
        started: float,
    ) -> tuple[LocalInventoryPackage, bool]:
        planning_pkg: LocalInventoryPackage | None = None
        planning_record: LocalCsvImport | None = None
        planning_rows: tuple[LocalCsvImportRow, ...] = ()

        plan_started = time.perf_counter()
        # short planning TX — resolve rows under lock, then rollback.
        with self._client.begin_transaction() as planning_txn:  # type: ignore[attr-defined]
            with sql_repository_cursor(
                self._client, connection=planning_txn.connection
            ) as cur:  # type: ignore[arg-type]
                pkg = self._lock_package_row(
                    cur, inventory_id=inventory_id, export_id=export_id
                )
                if pkg.status == "CONFIRMED":
                    planning_txn.commit()
                    confirmed = self._hydrate_confirmed(pkg)
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    logger.info(
                        "local_inventory_package_confirm outcome=idempotent "
                        "package_id=%s import_id=%s inventory_id=%s duration_ms=%s",
                        confirmed.id,
                        confirmed.csv_import_id,
                        inventory_id,
                        duration_ms,
                    )
                    return confirmed, True

                if pkg.status != "PREVIEWED" and pkg.status not in {
                    "MATERIALIZING",
                    "MATERIALIZATION_FAILED",
                    "REQUIRES_REVIEW",
                }:
                    raise LocalInventoryPackageImportError(
                        "PACKAGE_INVALID_STATUS",
                        f"Package status {pkg.status!r} cannot be confirmed "
                        "(allowed: PREVIEWED|MATERIALIZING|MATERIALIZATION_FAILED|REQUIRES_REVIEW → CONFIRMED)",
                    )

                record, rows_to_import, csv_confirmed = (
                    self._csv_import_repo.select_rows_to_import_on_cursor(  # type: ignore[attr-defined]
                        cur,
                        inventory_id=inventory_id,
                        export_id=export_id,
                        conflict_policy=conflict_policy,
                    )
                )
                if csv_confirmed:
                    planning_txn.commit()
                    csv_import = self._csv_import_repo.get_by_id(pkg.csv_import_id)
                    confirmed = replace(pkg, csv_import=csv_import)
                    duration_ms = int((time.perf_counter() - started) * 1000)
                    logger.info(
                        "local_inventory_package_confirm outcome=idempotent "
                        "package_id=%s import_id=%s inventory_id=%s duration_ms=%s",
                        confirmed.id,
                        confirmed.csv_import_id,
                        inventory_id,
                        duration_ms,
                    )
                    return confirmed, True

                planning_pkg = pkg
                planning_record = record
                planning_rows = rows_to_import
            planning_txn.rollback(expected=True)

        assert planning_pkg is not None and planning_record is not None

        log_confirm_stage(
            logger, "PLAN", plan_started,
            package_id=planning_pkg.id, import_id=planning_pkg.csv_import_id,
        )
        # stage evidence outside SQL locks.
        stage_evidence(planning_pkg, planning_record, planning_rows)

        # apply TX — confirm under lock and commit once.
        apply_started = time.perf_counter()
        with self._client.begin_transaction() as apply_txn:  # type: ignore[attr-defined]
            confirmed, duplicate = self._confirm_under_lock(
                inventory_id=inventory_id,
                export_id=export_id,
                conflict_policy=conflict_policy,
                confirmed_by_user_id=confirmed_by_user_id,
                apply_productive=apply_productive,
                clock_now=clock_now,
                owner=owner,
                lease_sec=lease_sec,
                connection=apply_txn.connection,
            )
            apply_txn.commit()
        log_confirm_stage(
            logger, "APPLY", apply_started,
            package_id=confirmed.id, import_id=confirmed.csv_import_id,
        )

        self._log_confirm_outcome(
            confirmed=confirmed,
            duplicate=duplicate,
            inventory_id=inventory_id,
            started=started,
        )
        return confirmed, duplicate

    def _confirm_under_lock(
        self,
        *,
        inventory_id: str,
        export_id: str,
        conflict_policy: str,
        confirmed_by_user_id: str | None,
        apply_productive: PackageConfirmProductiveApplier,
        clock_now: Callable[[], datetime],
        owner: str,
        lease_sec: int,
        connection: object,
    ) -> tuple[LocalInventoryPackage, bool]:
        with sql_repository_cursor(self._client, connection=connection) as cur:  # type: ignore[arg-type]
            pkg = self._lock_package_row(
                cur, inventory_id=inventory_id, export_id=export_id
            )
            if pkg.status == "CONFIRMED":
                return self._hydrate_confirmed(pkg), True

            if pkg.status not in {
                "PREVIEWED",
                "MATERIALIZING",
                "MATERIALIZATION_FAILED",
                "REQUIRES_REVIEW",
            }:
                raise LocalInventoryPackageImportError(
                    "PACKAGE_INVALID_STATUS",
                    f"Package status {pkg.status!r} cannot be confirmed "
                    "(allowed: PREVIEWED|MATERIALIZING|MATERIALIZATION_FAILED|REQUIRES_REVIEW → CONFIRMED)",
                )

            def _apply(
                record: LocalCsvImport,
                rows_to_import: tuple[LocalCsvImportRow, ...],
                confirmed_by_user_id: str | None,
                *,
                cursor: SqlCursorLike | None = None,
            ) -> tuple[LocalCsvProductiveResult, ...]:
                return apply_productive(
                    record, rows_to_import, confirmed_by_user_id, pkg, cursor=cursor
                )

            csv_record, duplicate = self._csv_import_repo.confirm_import_atomically(
                inventory_id=inventory_id,
                export_id=export_id,
                conflict_policy=conflict_policy,
                confirmed_by_user_id=confirmed_by_user_id,
                apply_productive=_apply,
                clock_now=clock_now,
                cursor=cur,
                owner=owner,
                lease_sec=lease_sec,
            )
            now = clock_now()
            assert isinstance(now, datetime)
            cur.execute(
                "UPDATE local_inventory_packages SET status=?, confirmed_at=NULL, "
                "confirmed_by_user_id=?, materialization_owner=?, "
                "materialization_lease_expires_at=?, fencing_version=?, updated_at=? "
                "WHERE id=? AND status IN "
                "('PREVIEWED', 'MATERIALIZING', 'MATERIALIZATION_FAILED', 'REQUIRES_REVIEW')",
                (
                    "MATERIALIZING",
                    confirmed_by_user_id,
                    csv_record.materialization_owner,
                    csv_record.materialization_lease_expires_at,
                    int(csv_record.fencing_version),
                    now,
                    pkg.id,
                ),
            )
            if cur.rowcount != 1:
                raise LocalInventoryPackageImportError(
                    "PACKAGE_CONFIRM_CONFLICT",
                    "Package was modified concurrently; confirm aborted",
                )
            confirmed = replace(
                pkg,
                status="MATERIALIZING",
                confirmed_at=None,
                confirmed_by_user_id=confirmed_by_user_id,
                materialization_owner=csv_record.materialization_owner,
                materialization_lease_expires_at=csv_record.materialization_lease_expires_at,
                fencing_version=int(csv_record.fencing_version or 0),
                updated_at=now,
                csv_import=csv_record,
            )
            return confirmed, duplicate

    def _lock_package_row(
        self,
        cur: SqlCursorLike,
        *,
        inventory_id: str,
        export_id: str,
    ) -> LocalInventoryPackage:
        """UPDLOCK package row (caller owns surrounding transaction)."""
        cur.execute(
            f"SELECT {_PKG_COLS} FROM local_inventory_packages "
            "WITH (UPDLOCK, ROWLOCK) WHERE inventory_id = ? AND export_id = ?",
            (inventory_id, export_id),
        )
        row = cur.fetchone()
        if row is None:
            raise LocalInventoryPackageImportError(
                PACKAGE_NOT_FOUND, "Package not found for export_id"
            )
        photos = self._load_photos(cur, str(getattr(row, "id")))
        raw_events = self._load_raw_events(cur, str(getattr(row, "id")))
        return _package_from_db(row, photos, raw_events)

    def _hydrate_confirmed(self, pkg: LocalInventoryPackage) -> LocalInventoryPackage:
        csv_import = self._csv_import_repo.get_by_id(pkg.csv_import_id)
        return replace(pkg, csv_import=csv_import)

    def check_materialization_batch(
        self, *, package_id: str, owner: str, fencing_version: int, repairing: bool,
    ) -> None:
        """Hold package, import and writable-inventory locks through a scoped batch."""
        with sql_repository_cursor(self._client) as cur:
            cur.execute(
                "SELECT csv_import_id, inventory_id FROM local_inventory_packages "
                "WITH (UPDLOCK, ROWLOCK) WHERE id = ?", (package_id,),
            )
            package = cur.fetchone()
            if package is None:
                raise LocalCsvImportError(LOCAL_CSV_LEASE_LOST, "Materialization package is missing")
            cur.execute(
                "SELECT status, materialization_owner, fencing_version FROM local_csv_imports "
                "WITH (UPDLOCK, ROWLOCK) WHERE id = ?", (str(package.csv_import_id),),
            )
            lease = cur.fetchone()
            may_repair = repairing and lease is not None and lease.status == "CONFIRMED"
            if not may_repair and (
                lease is None or lease.status != "MATERIALIZING"
                or lease.materialization_owner != owner
                or int(lease.fencing_version) != fencing_version
            ):
                raise LocalCsvImportError(LOCAL_CSV_LEASE_LOST, "Materialization lease was superseded")
            default_require_inventory_writable_on_cursor(cur, str(package.inventory_id))

    def finalize_package_confirmation(
        self,
        *,
        package_id: str,
        clock_now: Callable[[], datetime],
        confirmed_by_user_id: str | None = None,
        owner: str | None = None,
        expected_fencing_version: int | None = None,
    ) -> LocalInventoryPackage:
        with self._client.begin_transaction() as txn:  # type: ignore[attr-defined]
            with sql_repository_cursor(
                self._client, connection=txn.connection
            ) as cur:  # type: ignore[arg-type]
                cur.execute(
                    f"SELECT {_PKG_COLS} FROM local_inventory_packages "
                    "WITH (UPDLOCK, ROWLOCK) WHERE id = ?",
                    ((package_id or "").strip(),),
                )
                row = cur.fetchone()
                if row is None:
                    raise LocalInventoryPackageImportError(
                        PACKAGE_NOT_FOUND, "Package not found"
                    )
                photos = self._load_photos(cur, str(getattr(row, "id")))
                raw_events = self._load_raw_events(cur, str(getattr(row, "id")))
                pkg = _package_from_db(row, photos, raw_events)
                now = clock_now()
                csv_import = self._csv_import_repo.finalize_import_confirmation_on_cursor(
                    cur,
                    import_id=pkg.csv_import_id,
                    clock_now=clock_now,
                    confirmed_by_user_id=confirmed_by_user_id,
                    owner=owner,
                    expected_fencing_version=expected_fencing_version,
                    require_inventory_writable_on_cursor=(
                        default_require_inventory_writable_on_cursor
                    ),
                )
                if pkg.status != "CONFIRMED":
                    cur.execute(
                        "UPDATE local_inventory_packages SET status=?, confirmed_at=?, "
                        "confirmed_by_user_id=?, materialization_owner=NULL, "
                        "materialization_lease_expires_at=NULL, updated_at=? "
                        "WHERE id=? AND status IN "
                        "('PREVIEWED', 'MATERIALIZING', 'MATERIALIZATION_FAILED', 'REQUIRES_REVIEW')",
                        (
                            "CONFIRMED",
                            now,
                            confirmed_by_user_id or pkg.confirmed_by_user_id,
                            now,
                            pkg.id,
                        ),
                    )
                    if cur.rowcount != 1:
                        raise LocalInventoryPackageImportError(
                            "PACKAGE_CONFIRM_CONFLICT",
                            "Package was modified concurrently; finalize aborted",
                        )
                    confirmed = replace(
                        pkg,
                        status="CONFIRMED",
                        confirmed_at=now,
                        confirmed_by_user_id=confirmed_by_user_id or pkg.confirmed_by_user_id,
                        updated_at=now,
                        csv_import=csv_import,
                    )
                else:
                    confirmed = replace(pkg, csv_import=csv_import)
            txn.commit()
            return confirmed

    def mark_materialization_failed(
        self,
        *,
        package_id: str,
        error_code: str,
        clock_now: Callable[[], datetime],
        requires_review: bool = False,
        next_retry_at: datetime | None = None,
        owner: str | None = None,
        expected_fencing_version: int | None = None,
    ) -> LocalInventoryPackage:
        with self._client.begin_transaction() as txn:  # type: ignore[attr-defined]
            with sql_repository_cursor(
                self._client, connection=txn.connection
            ) as cur:  # type: ignore[arg-type]
                cur.execute(
                    f"SELECT {_PKG_COLS} FROM local_inventory_packages "
                    "WITH (UPDLOCK, ROWLOCK) WHERE id = ?",
                    ((package_id or "").strip(),),
                )
                row = cur.fetchone()
                if row is None:
                    raise LocalInventoryPackageImportError(
                        PACKAGE_NOT_FOUND, "Package not found"
                    )
                photos = self._load_photos(cur, str(getattr(row, "id")))
                raw_events = self._load_raw_events(cur, str(getattr(row, "id")))
                pkg = _package_from_db(row, photos, raw_events)
                if pkg.status == "CONFIRMED":
                    csv_import = self._csv_import_repo.get_by_id(pkg.csv_import_id)
                    txn.commit()
                    return replace(pkg, csv_import=csv_import)
                now = clock_now()
                csv_import = self._csv_import_repo.mark_materialization_failed_on_cursor(
                    cur,
                    import_id=pkg.csv_import_id,
                    error_code=error_code,
                    clock_now=clock_now,
                    requires_review=requires_review,
                    next_retry_at=next_retry_at,
                    owner=owner,
                    expected_fencing_version=expected_fencing_version,
                )
                failed_status = (
                    "REQUIRES_REVIEW" if requires_review else "MATERIALIZATION_FAILED"
                )
                cur.execute(
                    "UPDATE local_inventory_packages SET status=?, "
                    "materialization_owner=NULL, materialization_lease_expires_at=NULL, "
                    "updated_at=? "
                    "WHERE id=? AND status IN "
                    "('MATERIALIZING', 'MATERIALIZATION_FAILED', 'PREVIEWED', 'REQUIRES_REVIEW')",
                    (failed_status, now, pkg.id),
                )
                failed = replace(
                    pkg,
                    status=failed_status,
                    updated_at=now,
                    csv_import=csv_import,
                )
            txn.commit()
            return failed

    def _log_confirm_outcome(
        self,
        *,
        confirmed: LocalInventoryPackage,
        duplicate: bool,
        inventory_id: str,
        started: float,
    ) -> None:
        duration_ms = int((time.perf_counter() - started) * 1000)
        productive_count = sum(
            1
            for r in (confirmed.csv_import.rows if confirmed.csv_import else ())
            if r.status == "IMPORTED"
        )
        logger.info(
            "local_inventory_package_confirm outcome=%s package_id=%s import_id=%s "
            "inventory_id=%s productive_rows=%s duration_ms=%s",
            "idempotent" if duplicate else "confirmed",
            confirmed.id,
            confirmed.csv_import_id,
            inventory_id,
            productive_count,
            duration_ms,
        )

    def _load_photos(self, cur: SqlCursorLike, package_id: str) -> tuple[LocalInventoryPackagePhoto, ...]:
        cur.execute(
            "SELECT id, package_id, capture_photo_id, client_file_id, sequence_number, "
            "file_name, mime_type, size_bytes, sha256, width, height, asset_variant, "
            "staging_path, source_asset_id "
            "FROM local_inventory_package_photos WHERE package_id = ? "
            "ORDER BY sequence_number, file_name",
            (package_id,),
        )
        return tuple(_photo_from_db(r) for r in cur.fetchall())

    def _load_raw_events(
        self, cur: SqlCursorLike, package_id: str
    ) -> tuple[LocalInventoryPackageRawEvent, ...]:
        cur.execute(
            "SELECT id, package_id, inventory_id, export_id, capture_session_id, event_id, "
            "sequence, scanner_sequence, received_at_utc, record_type, payload_bytes_b64, "
            "payload_text, payload_utf8_valid, payload_sha256, transport_kind, transport_detail, "
            "classification, accepted, capture_photo_id, photo_status, recognition_error, "
            "original_json "
            "FROM local_inventory_package_raw_events WHERE package_id = ? "
            "ORDER BY sequence, event_id",
            (package_id,),
        )
        return tuple(_raw_event_from_db(r) for r in cur.fetchall())

    def _hydrate(self, cur: object, row: object) -> LocalInventoryPackage:
        photos = self._load_photos(cur, str(getattr(row, "id")))  # type: ignore[arg-type]
        raw_events = self._load_raw_events(cur, str(getattr(row, "id")))  # type: ignore[arg-type]
        pkg = _package_from_db(row, photos, raw_events)
        csv_import = self._csv_import_repo.get_by_id(pkg.csv_import_id)
        return replace(pkg, csv_import=csv_import)

    def _persist(self, cur: object, record: LocalInventoryPackage) -> None:
        if record.raw_events and not record.raw_events_jsonl:
            raise LocalInventoryPackageImportError(
                "PACKAGE_RAW_EVENTS_MISSING",
                "package with raw events is missing durable jsonl bytes",
            )
        cur.execute(  # type: ignore[attr-defined]
            "INSERT INTO local_inventory_packages "
            "(id, inventory_id, export_id, csv_import_id, package_kind, package_version, status, "
            "package_checksum_sha256, csv_checksum_sha256, expected_photo_count, "
            "included_photo_count, aisle_id, capture_session_id, freeze_id, staging_dir, "
            "confirmed_at, confirmed_by_user_id, created_at, updated_at, "
            "raw_event_count, raw_events_checksum_sha256, raw_events_jsonl) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                record.id,
                record.inventory_id,
                record.export_id,
                record.csv_import_id,
                record.package_kind,
                record.package_version,
                record.status,
                record.package_checksum_sha256,
                record.csv_checksum_sha256,
                record.expected_photo_count,
                record.included_photo_count,
                record.aisle_id,
                record.capture_session_id,
                record.freeze_id,
                record.staging_dir,
                record.confirmed_at,
                record.confirmed_by_user_id,
                record.created_at,
                record.updated_at,
                record.raw_event_count,
                record.raw_events_checksum_sha256,
                _jsonl_param(record.raw_events_jsonl),
            ),
        )
        for photo in record.photos:
            cur.execute(  # type: ignore[attr-defined]
                "INSERT INTO local_inventory_package_photos "
                "(id, package_id, capture_photo_id, client_file_id, sequence_number, file_name, "
                "mime_type, size_bytes, sha256, width, height, asset_variant, staging_path, "
                "source_asset_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    photo.id,
                    photo.package_id,
                    photo.capture_photo_id,
                    photo.client_file_id,
                    photo.sequence_number,
                    photo.file_name,
                    photo.mime_type,
                    photo.size_bytes,
                    photo.sha256,
                    photo.width,
                    photo.height,
                    photo.asset_variant,
                    photo.staging_path,
                    photo.source_asset_id,
                ),
            )
        if record.raw_events:
            insert_sql = (
                "INSERT INTO local_inventory_package_raw_events "
                "(id, package_id, inventory_id, export_id, capture_session_id, event_id, "
                "sequence, scanner_sequence, received_at_utc, record_type, payload_bytes_b64, "
                "payload_text, payload_utf8_valid, payload_sha256, transport_kind, "
                "transport_detail, classification, accepted, capture_photo_id, photo_status, "
                "recognition_error, original_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
            )
            params = [
                (
                    event.id,
                    event.package_id,
                    event.inventory_id,
                    event.export_id,
                    event.capture_session_id,
                    event.event_id,
                    event.sequence,
                    event.scanner_sequence,
                    event.received_at_utc,
                    event.record_type,
                    event.payload_bytes_b64,
                    event.payload_text,
                    1 if event.payload_utf8_valid else 0,
                    event.payload_sha256,
                    event.transport_kind,
                    event.transport_detail,
                    event.classification,
                    None if event.accepted is None else (1 if event.accepted else 0),
                    event.capture_photo_id,
                    event.photo_status,
                    event.recognition_error,
                    event.original_json,
                )
                for event in record.raw_events
            ]
            for batch in chunked(params, 80):
                cursor_executemany(
                    cur,  # type: ignore[arg-type]
                    insert_sql,
                    batch,
                    operation="package_raw_events_insert",
                    use_fast_executemany=False,
                )
