"""Preview, confirm, and fetch local inventory ZIP packages."""

from __future__ import annotations

import logging
import shutil
import tempfile
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter
from typing import BinaryIO, cast

from src.application.dto.uploaded_file import UploadedFile
from src.application.errors import DuplicateUploadIdempotencyKeyError
from src.application.ports.clock import Clock
from src.application.ports.local_csv_import_repository import LocalCsvImportRepository
from src.application.ports.local_csv_inventory_result_writer import LocalCsvInventoryResultWriter
from src.application.ports.local_inventory_package_repository import (
    LocalInventoryPackageRepository,
    PackageConfirmEvidenceStager,
)
from src.application.ports.repositories import (
    AisleRepository,
    ClientRepository,
    InventoryRepository,
)
from src.application.ports.sql_cursor import SqlCursorLike
from src.application.services.aisle_source_asset_materializer import AisleSourceAssetMaterializer
from src.application.services.dinamic_scanner_aisle_resolver import DinamicScannerAisleResolver
from src.application.services.import_canonical_position_materializer import (
    ImportCanonicalPositionMaterializer,
)
from src.application.services.local_csv_parser import (
    LocalCsvDocumentError,
    ParsedLocalCsv,
    parse_local_csv,
)
from src.application.services.local_csv_position_materializer import LocalCsvPositionMaterializer
from src.application.services.local_inventory_package_client_file_id import (
    fit_source_asset_upload_client_file_id,
)
from src.application.services.local_inventory_package_parser import (
    LocalInventoryPackageError,
    ParsedLocalInventoryPackage,
    parse_local_inventory_package,
)
from src.application.services.local_inventory_package_raw_events import (
    ParsedRawPhysicalEvent,
)
from src.application.services.local_inventory_package_row_gate import assert_package_csv_rows_ready
from src.application.use_cases.inventories.manage_local_csv_import import PreviewLocalCsvImport
from src.domain.assets.entities import SourceAsset
from src.domain.dinamic_scanner_txt.constants import SCANNER_TXT_PENDING_AISLE_ID
from src.domain.dinamic_scanner_txt.errors import DinamicScannerTxtImportError
from src.domain.inventory.entities import (
    Inventory,
    InventoryProcessingMode,
    InventoryStatus,
)
from src.domain.local_csv_import.entities import (
    LocalCsvImport,
    LocalCsvImportRow,
    LocalCsvProductiveResult,
)
from src.domain.local_csv_import.errors import (
    CONFLICT_POLICIES,
    LOCAL_CSV_LEASE_LOST,
    LOCAL_CSV_MATERIALIZATION_FAILED,
    LocalCsvImportError,
)
from src.domain.local_inventory_package.entities import (
    LocalInventoryPackage,
    LocalInventoryPackagePhoto,
    LocalInventoryPackageRawEvent,
    package_replay_identity,
)
from src.domain.local_inventory_package.errors import (
    PACKAGE_INVENTORY_MISMATCH,
    PACKAGE_NO_PRODUCTIVE_ROWS,
    PACKAGE_NOT_FOUND,
    LocalInventoryPackageDisabledError,
    LocalInventoryPackageImportError,
)
from src.domain.local_inventory_package.scanner_metadata import (
    LocalScannerPackageImportMetadata,
)
from src.observability.package_confirm import log_confirm_stage

logger = logging.getLogger(__name__)


@contextmanager
def _confirm_stage(stage: str, package: LocalInventoryPackage) -> Iterator[None]:
    started = perf_counter()
    try:
        yield
    finally:
        log_confirm_stage(
            logger, stage, started, package_id=package.id, import_id=package.csv_import_id
        )



class PreviewLocalInventoryPackage:
    def __init__(
        self,
        *,
        inventory_repo: InventoryRepository,
        aisle_repo: AisleRepository,
        client_repo: ClientRepository,
        csv_import_repo: LocalCsvImportRepository,
        package_repo: LocalInventoryPackageRepository,
        csv_preview: PreviewLocalCsvImport,
        clock: Clock,
        enabled: bool,
        staging_root: Path | None = None,
    ) -> None:
        self._inventory_repo = inventory_repo
        self._aisle_repo = aisle_repo
        self._client_repo = client_repo
        self._csv_import_repo = csv_import_repo
        self._package_repo = package_repo
        self._csv_preview = csv_preview
        self._clock = clock
        self._enabled = enabled
        self._staging_root = staging_root

    def execute(
        self,
        *,
        inventory_id: str,
        content: bytes | BinaryIO,
        authorized_client_id: str | None = None,
    ) -> LocalInventoryPackage:
        if not self._enabled:
            raise LocalInventoryPackageDisabledError()
        try:
            parsed = parse_local_inventory_package(content)
        except LocalInventoryPackageError as exc:
            raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc

        if parsed.inventory_id != inventory_id:
            raise LocalInventoryPackageImportError(
                PACKAGE_INVENTORY_MISMATCH,
                (
                    "Package inventory_id does not match the path inventory_id "
                    f"(package={parsed.inventory_id!r} path={inventory_id!r} "
                    f"export_id={parsed.export_id!r})"
                ),
            )

        self._ensure_inventory_from_manifest(inventory_id=inventory_id, parsed=parsed)
        inventory = self._inventory_repo.get_by_id(inventory_id)
        if inventory is None:
            raise LocalInventoryPackageImportError(
                "INVENTORY_NOT_FOUND", f"Inventory {inventory_id} not found"
            )
        if authorized_client_id:
            authorized = authorized_client_id.strip()
            inv_client = (inventory.client_id or "").strip()
            if not inv_client or inv_client != authorized:
                raise LocalInventoryPackageImportError(
                    "PACKAGE_CLIENT_MISMATCH",
                    "Inventory client_id does not match authorized client",
                )

        existing = self._package_repo.get_by_export_id(
            inventory_id=inventory_id, export_id=parsed.export_id
        )
        if existing is not None:
            existing_fp = package_replay_identity(
                existing.package_checksum_sha256, existing.csv_checksum_sha256
            )
            new_fp = package_replay_identity(
                parsed.package_checksum_sha256, parsed.csv_checksum_sha256
            )
            if existing_fp != new_fp:
                raise LocalInventoryPackageImportError(
                    "LOCAL_INVENTORY_PACKAGE_EXPORT_CONFLICT",
                    "export_id already exists with different package content",
                )
            return existing

        try:
            parsed_csv = parse_local_csv(parsed.csv_bytes)
        except LocalCsvDocumentError as exc:
            if exc.code == "CSV_EMPTY" and parsed.raw_events:
                parsed_csv = _empty_csv_from_package(parsed)
            else:
                raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc

        aisle_id, aisle_code, aisle_will_be_created = self._resolve_scanner_aisle_binding(
            inventory_id=inventory_id,
            parsed=parsed,
        )
        pending = (
            frozenset({SCANNER_TXT_PENDING_AISLE_ID})
            if aisle_id == SCANNER_TXT_PENDING_AISLE_ID
            else None
        )
        try:
            csv_record = self._csv_preview.execute_from_parsed(
                inventory_id=inventory_id,
                parsed=parsed_csv,
                pending_aisle_ids=pending,
            )
        except LocalCsvImportError as exc:
            raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc

        metadata = LocalScannerPackageImportMetadata(
            aisle_code=aisle_code,
            aisle_will_be_created=aisle_will_be_created,
            client_id=str(parsed.manifest.get("client_id") or "").strip() or None,
            client_supplier_id=(
                str(parsed.manifest.get("client_supplier_id") or "").strip() or None
            ),
            inventory_name=str(parsed.manifest.get("inventory_name") or "").strip() or None,
            inventory_provisional=bool(parsed.manifest.get("inventory_provisional")),
        )
        csv_record = self._csv_import_repo.save(
            replace(csv_record, source_metadata_json=metadata.to_json())
        )

        try:
            assert_package_csv_rows_ready(csv_record.rows)
        except LocalInventoryPackageImportError as exc:
            if exc.code != PACKAGE_NO_PRODUCTIVE_ROWS or not parsed.raw_events:
                raise
        self._validate_photo_row_linkage(csv_record, parsed)

        package_id = str(uuid.uuid4())
        staging_dir = self._make_staging_dir(package_id)
        photos = self._stage_photos(package_id, staging_dir, parsed)
        now = self._clock.now()
        record = LocalInventoryPackage(
            id=package_id,
            inventory_id=inventory_id,
            export_id=parsed.export_id,
            csv_import_id=csv_record.id,
            package_kind=parsed.package_kind,
            package_version=parsed.package_version,
            status="PREVIEWED",
            package_checksum_sha256=parsed.package_checksum_sha256,
            csv_checksum_sha256=parsed.csv_checksum_sha256,
            expected_photo_count=parsed.expected_photo_count,
            included_photo_count=parsed.included_photo_count,
            aisle_id=aisle_id,
            capture_session_id=parsed.capture_session_id,
            freeze_id=parsed.freeze_id,
            staging_dir=str(staging_dir),
            created_at=now,
            updated_at=now,
            photos=photos,
            csv_import=csv_record,
            raw_event_count=len(parsed.raw_events),
            raw_events_checksum_sha256=parsed.raw_events_checksum_sha256,
            raw_events_jsonl=parsed.raw_events_bytes,
            raw_events=_raw_events_from_parsed(package_id, parsed),
        )
        if parsed.raw_events_bytes:
            (staging_dir / "raw_events.jsonl").write_bytes(parsed.raw_events_bytes)
        return self._package_repo.stage_or_get_existing(record)

    def _ensure_inventory_from_manifest(
        self,
        *,
        inventory_id: str,
        parsed: ParsedLocalInventoryPackage,
    ) -> None:
        if self._inventory_repo.get_by_id(inventory_id) is not None:
            return
        manifest = parsed.manifest
        if not manifest.get("inventory_provisional"):
            raise LocalInventoryPackageImportError(
                "INVENTORY_NOT_FOUND",
                f"Inventory {inventory_id} not found",
            )
        name = str(manifest.get("inventory_name") or inventory_id).strip()
        client_id = str(manifest.get("client_id") or "").strip()
        if not client_id:
            raise LocalInventoryPackageImportError(
                "INVENTORY_CLIENT_REQUIRED",
                "Package missing client_id for provisional inventory",
            )
        if self._client_repo.get_by_id(client_id) is None:
            raise LocalInventoryPackageImportError(
                "CLIENT_NOT_FOUND",
                f"Client {client_id} not found",
            )
        now = self._clock.now()
        inventory = Inventory(
            id=inventory_id,
            name=name,
            status=InventoryStatus.DRAFT,
            created_at=now,
            updated_at=now,
            processing_mode=InventoryProcessingMode.PRODUCTION,
            client_id=client_id,
        )
        self._inventory_repo.save(inventory)

    def _resolve_scanner_aisle_binding(
        self,
        *,
        inventory_id: str,
        parsed: ParsedLocalInventoryPackage,
    ) -> tuple[str, str, bool]:
        manifest = parsed.manifest
        aisle_code = str(manifest.get("aisle_code") or "").strip()
        manifest_aisle_id = (parsed.aisle_id or "").strip() or None
        if manifest_aisle_id and manifest_aisle_id != SCANNER_TXT_PENDING_AISLE_ID:
            aisle = self._aisle_repo.get_by_id(manifest_aisle_id)
            if aisle is not None and aisle.inventory_id == inventory_id:
                return (
                    manifest_aisle_id,
                    aisle_code or aisle.code,
                    False,
                )
        if aisle_code:
            existing = self._aisle_repo.get_by_inventory_and_code(
                inventory_id,
                aisle_code,
            )
            if existing is not None:
                return existing.id, aisle_code, False
            return SCANNER_TXT_PENDING_AISLE_ID, aisle_code, True
        if manifest_aisle_id:
            aisle = self._aisle_repo.get_by_id(manifest_aisle_id)
            if aisle is not None and aisle.inventory_id == inventory_id:
                return manifest_aisle_id, aisle.code, False
        raise LocalInventoryPackageImportError(
            "PACKAGE_AISLE_REQUIRED",
            "Package must declare aisle_code or a known aisle_id",
        )

    def _make_staging_dir(self, package_id: str) -> Path:
        root = self._staging_root or Path(tempfile.gettempdir()) / "dinamic_local_packages"
        path = root / package_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def _stage_photos(
        self,
        package_id: str,
        staging_dir: Path,
        parsed: ParsedLocalInventoryPackage,
    ) -> tuple[LocalInventoryPackagePhoto, ...]:
        photos: list[LocalInventoryPackagePhoto] = []
        for photo in parsed.photos:
            safe_name = Path(photo.file_name).name
            dest = staging_dir / safe_name
            dest.write_bytes(photo.content)
            photos.append(
                LocalInventoryPackagePhoto(
                    id=str(uuid.uuid4()),
                    package_id=package_id,
                    capture_photo_id=photo.capture_photo_id,
                    client_file_id=photo.client_file_id,
                    sequence_number=photo.sequence_number,
                    file_name=safe_name,
                    mime_type=photo.mime_type,
                    size_bytes=photo.size_bytes,
                    sha256=photo.sha256,
                    width=photo.width,
                    height=photo.height,
                    asset_variant=photo.asset_variant,
                    staging_path=str(dest),
                )
            )
        return tuple(photos)

    @staticmethod
    def _missing_capture_photo_ids(manifest: dict[str, object]) -> frozenset[str]:
        raw = manifest.get("missing_photos")
        if not isinstance(raw, list):
            return frozenset()
        ids: set[str] = set()
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            capture_photo_id = str(entry.get("capture_photo_id") or "").strip()
            if capture_photo_id:
                ids.add(capture_photo_id)
        return frozenset(ids)

    @staticmethod
    def _validate_photo_row_linkage(
        csv_record: LocalCsvImport, parsed: ParsedLocalInventoryPackage
    ) -> None:
        by_photo = {p.capture_photo_id: p for p in parsed.photos}
        missing_ids = (
            PreviewLocalInventoryPackage._missing_capture_photo_ids(parsed.manifest)
            if parsed.status == "PARTIAL"
            else frozenset()
        )
        for row in csv_record.rows:
            if row.status == "REJECTED" or row.is_audit_only:
                continue
            if not (row.capture_photo_id or "").strip():
                continue
            if row.capture_photo_id not in by_photo:
                if row.capture_photo_id in missing_ids:
                    continue
                raise LocalInventoryPackageImportError(
                    "PACKAGE_ROW_PHOTO_MISSING",
                    f"CSV row {row.row_number} has no matching package photo "
                    f"for capture_photo_id={row.capture_photo_id}",
                )


class ConfirmLocalInventoryPackage:
    def __init__(
        self,
        *,
        package_repo: LocalInventoryPackageRepository,
        csv_import_repo: LocalCsvImportRepository,
        result_writer: LocalCsvInventoryResultWriter,
        materializer: AisleSourceAssetMaterializer,
        aisle_repo: AisleRepository,
        inventory_repo: InventoryRepository,
        aisle_resolver: DinamicScannerAisleResolver,
        clock: Clock,
        enabled: bool,
        position_materializer: LocalCsvPositionMaterializer | None = None,
        canonical_position_materializer: ImportCanonicalPositionMaterializer | None = None,
        materialization_lease_sec: int = 120,
        staging_root: Path | None = None,
        reuse_cursor_connection: Callable[[], AbstractContextManager[None]] = nullcontext,
        atomic_batch: Callable[[], AbstractContextManager[None]] = nullcontext,
    ) -> None:
        self._package_repo = package_repo
        self._csv_import_repo = csv_import_repo
        self._result_writer = result_writer
        self._materializer = materializer
        self._aisle_repo = aisle_repo
        self._inventory_repo = inventory_repo
        self._aisle_resolver = aisle_resolver
        self._clock = clock
        self._enabled = enabled
        self._position_materializer = position_materializer
        self._canonical_position_materializer = canonical_position_materializer
        self._materialization_lease_sec = materialization_lease_sec
        self._reuse_cursor_connection = reuse_cursor_connection
        self._atomic_batch = atomic_batch
        self._staging_root = staging_root or Path(tempfile.gettempdir()) / "dinamic_local_packages"

    def _materialize_pending_aisle(
        self,
        *,
        inventory_id: str,
        package: LocalInventoryPackage,
        client_supplier_id: str | None,
    ) -> LocalInventoryPackage:
        csv_import = package.csv_import
        if csv_import is None:
            csv_import = self._csv_import_repo.get_by_id(package.csv_import_id)
        if csv_import is None:
            return package
        metadata = LocalScannerPackageImportMetadata.from_json(
            csv_import.source_metadata_json
        )
        if metadata is None or not metadata.aisle_will_be_created:
            return package
        confirm_supplier = (client_supplier_id or "").strip() or None
        manifest_supplier = (metadata.client_supplier_id or "").strip() or None
        effective_supplier = confirm_supplier or manifest_supplier
        allow_unassigned_supplier = effective_supplier is None
        try:
            created, _ = self._aisle_resolver.create_for_confirm(
                inventory_id=inventory_id,
                aisle_code=metadata.aisle_code,
                client_supplier_id=effective_supplier,
                allow_unassigned_supplier=allow_unassigned_supplier,
            )
        except DinamicScannerTxtImportError as exc:
            raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc
        if not any(row.aisle_id == SCANNER_TXT_PENDING_AISLE_ID for row in csv_import.rows):
            return replace(package, aisle_id=created.id, csv_import=csv_import)
        updated_rows = tuple(replace(row, aisle_id=created.id) for row in csv_import.rows)
        metadata = LocalScannerPackageImportMetadata(
            aisle_code=metadata.aisle_code,
            aisle_will_be_created=metadata.aisle_will_be_created,
            client_id=metadata.client_id,
            client_supplier_id=metadata.client_supplier_id,
            inventory_name=metadata.inventory_name,
            inventory_provisional=metadata.inventory_provisional,
            aisle_created_on_confirm=True,
        )
        csv_import = self._csv_import_repo.save(
            replace(
                csv_import,
                rows=updated_rows,
                source_metadata_json=metadata.to_json(),
            )
        )
        return replace(package, aisle_id=created.id, csv_import=csv_import)

    def execute(
        self,
        *,
        inventory_id: str,
        export_id: str,
        conflict_policy: str = "SKIP",
        confirmed_by_user_id: str | None = None,
        owner: str | None = None,
        client_supplier_id: str | None = None,
    ) -> tuple[LocalInventoryPackage, bool]:
        started = perf_counter()
        from src.domain.inventory.write_policy import (
            InventoryNotWritableError,
            require_inventory_writable,
        )

        if not self._enabled:
            raise LocalInventoryPackageDisabledError()
        policy = (conflict_policy or "SKIP").strip().upper()
        if policy not in CONFLICT_POLICIES:
            raise LocalInventoryPackageImportError(
                "LOCAL_CSV_CONFLICT_POLICY_INVALID",
                f"conflict_policy must be one of: {', '.join(sorted(CONFLICT_POLICIES))}",
            )
        try:
            require_inventory_writable(
                self._inventory_repo.get_by_id(inventory_id),
                inventory_id=inventory_id,
            )
        except InventoryNotWritableError as exc:
            raise LocalInventoryPackageImportError(exc.code, exc.detail) from exc

        export_id = export_id.strip()
        package = self._package_repo.get_by_export_id(
            inventory_id=inventory_id, export_id=export_id
        )
        if package is None:
            raise LocalInventoryPackageImportError(
                PACKAGE_NOT_FOUND, "Package not found for export_id"
            )

        try:
            return self._confirm_package(
                package, inventory_id=inventory_id, export_id=export_id, policy=policy,
                confirmed_by_user_id=confirmed_by_user_id, owner=owner,
                client_supplier_id=client_supplier_id,
            )
        finally:
            log_confirm_stage(
                logger, "TOTAL", started, package_id=package.id, import_id=package.csv_import_id
            )

    def _confirm_package(
        self,
        package: LocalInventoryPackage,
        *,
        inventory_id: str,
        export_id: str,
        policy: str,
        confirmed_by_user_id: str | None,
        owner: str | None,
        client_supplier_id: str | None,
    ) -> tuple[LocalInventoryPackage, bool]:
        from src.domain.inventory.write_policy import (
            InventoryNotWritableError,
            require_inventory_writable,
        )
        from src.domain.local_csv_import.statuses import (
            LOCAL_CSV_IMPORT_STATUS_CONFIRMED,
            LOCAL_CSV_IMPORT_STATUS_MATERIALIZATION_FAILED,
            LOCAL_CSV_IMPORT_STATUS_MATERIALIZING,
            LOCAL_CSV_IMPORT_STATUS_PREVIEWED,
            LOCAL_CSV_IMPORT_STATUS_REQUIRES_REVIEW,
        )

        aisle_id_before_materialize = package.aisle_id
        package = self._materialize_pending_aisle(
            inventory_id=inventory_id,
            package=package,
            client_supplier_id=client_supplier_id,
        )
        if (
            package.status == "PREVIEWED"
            and package.aisle_id != aisle_id_before_materialize
        ):
            self._package_repo.replace_staged_package(package)

        if package.status == LOCAL_CSV_IMPORT_STATUS_CONFIRMED:
            productive = self._result_writer.list_published_for_import(package.csv_import_id)
            self._ensure_aisle_positions_from_productive(inventory_id, package, productive)
            self._mark_package_aisles_processed(package, productive)
            self._purge_confirmed_staging(package)
            return package, True

        if package.status not in {
            LOCAL_CSV_IMPORT_STATUS_PREVIEWED,
            LOCAL_CSV_IMPORT_STATUS_MATERIALIZING,
            LOCAL_CSV_IMPORT_STATUS_MATERIALIZATION_FAILED,
            LOCAL_CSV_IMPORT_STATUS_REQUIRES_REVIEW,
        }:
            raise LocalInventoryPackageImportError(
                "PACKAGE_INVALID_STATUS",
                f"Package status {package.status!r} cannot be confirmed "
                "(allowed: PREVIEWED|MATERIALIZING|MATERIALIZATION_FAILED|REQUIRES_REVIEW → CONFIRMED)",
            )

        staged_evidence: dict[str, str] = {}

        def stage_evidence(
            pkg: LocalInventoryPackage,
            record: LocalCsvImport,
            rows_to_import: tuple[LocalCsvImportRow, ...],
        ) -> dict[str, str]:
            nonlocal staged_evidence
            with _confirm_stage("STAGE_ASSETS", pkg), self._reuse_cursor_connection():
                self._assert_staging_files_exist(pkg)
                staged_evidence = self._stage_source_assets_for_rows(
                    pkg, record, rows_to_import
                )
            return staged_evidence

        def apply_productive_db(
            record: LocalCsvImport,
            rows_to_import: tuple[LocalCsvImportRow, ...],
            confirmed_by_user_id: str | None,
            package: LocalInventoryPackage,
            *,
            cursor: SqlCursorLike | None = None,
        ) -> tuple[LocalCsvProductiveResult, ...]:
            del package
            return self._apply_productive_db(
                record,
                rows_to_import,
                confirmed_by_user_id,
                asset_id_by_photo=staged_evidence,
                cursor=cursor,
            )

        claim_owner = (
            (owner or "").strip()
            or (confirmed_by_user_id or "").strip()
            or "system-package-import"
        )
        try:
            claimed, duplicate = self._package_repo.confirm_package_atomically(
                inventory_id=inventory_id,
                export_id=export_id,
                conflict_policy=policy,
                confirmed_by_user_id=confirmed_by_user_id,
                apply_productive=apply_productive_db,
                clock_now=self._clock.now,
                owner=claim_owner,
                lease_sec=self._materialization_lease_sec,
                stage_evidence=cast(PackageConfirmEvidenceStager, stage_evidence),
            )
        except LocalCsvImportError as exc:
            raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc
        except (FileNotFoundError, LocalInventoryPackageImportError) as exc:
            if isinstance(exc, LocalInventoryPackageImportError) and exc.code != "PACKAGE_STAGING_MISSING":
                raise
            # A concurrent confirm can finalize and purge after this caller planned its rows.
            latest = self._package_repo.get_by_export_id(
                inventory_id=inventory_id, export_id=export_id
            )
            if latest is not None and latest.status == LOCAL_CSV_IMPORT_STATUS_CONFIRMED:
                return latest, True
            raise
        if duplicate and claimed.status == LOCAL_CSV_IMPORT_STATUS_CONFIRMED:
            self._purge_confirmed_staging(claimed)
            return claimed, True

        fencing = int(
            (claimed.csv_import.fencing_version if claimed.csv_import is not None else 0)
            or claimed.fencing_version
            or 0
        )
        try:
            require_inventory_writable(
                self._inventory_repo.get_by_id(inventory_id),
                inventory_id=inventory_id,
            )
        except InventoryNotWritableError as exc:
            self._package_repo.mark_materialization_failed(
                package_id=claimed.id,
                error_code=exc.code,
                clock_now=self._clock.now,
                owner=claim_owner,
                expected_fencing_version=fencing,
            )
            raise LocalInventoryPackageImportError(exc.code, exc.detail) from exc

        repairing = (
            duplicate and claimed.csv_import is not None
            and claimed.csv_import.status == LOCAL_CSV_IMPORT_STATUS_CONFIRMED
        )

        from src.application.services.import_canonical_materialization_policy import (
            raise_for_canonical_failures,
        )
        from src.domain.local_csv_import.error_codes import (
            LOCAL_CSV_CANONICAL_MATERIALIZATION_REJECTED,
            LOCAL_CSV_MATERIALIZATION_EXHAUSTED,
            LOCAL_CSV_REQUIRES_REVIEW,
        )

        def check_batch() -> None:
            sql_check = getattr(self._package_repo, "check_materialization_batch", None)
            if sql_check is not None:
                try:
                    sql_check(
                        package_id=claimed.id, owner=claim_owner, fencing_version=fencing,
                        repairing=repairing,
                    )
                except InventoryNotWritableError as exc:
                    raise LocalCsvImportError(exc.code, exc.detail) from exc
                return
            record = self._csv_import_repo.get_by_id(claimed.csv_import_id)
            may_repair = repairing and record is not None and (
                record.status == LOCAL_CSV_IMPORT_STATUS_CONFIRMED
            )
            if not may_repair and (
                record is None or record.status != LOCAL_CSV_IMPORT_STATUS_MATERIALIZING
                or record.materialization_owner != claim_owner
                or record.fencing_version != fencing
            ):
                raise LocalCsvImportError(LOCAL_CSV_LEASE_LOST, "Materialization lease was superseded")
            try:
                require_inventory_writable(
                    self._inventory_repo.get_by_id(inventory_id), inventory_id=inventory_id
                )
            except InventoryNotWritableError as exc:
                raise LocalCsvImportError(exc.code, exc.detail) from exc

        productive = self._result_writer.list_for_import(claimed.csv_import_id)
        inventory = self._inventory_repo.get_by_id(inventory_id)
        try:
            with _confirm_stage("POSITIONS", claimed), self._reuse_cursor_connection():
                self._ensure_aisle_positions_from_productive(
                    inventory_id, claimed, productive,
                    inventory_client_id=inventory.client_id if inventory else None,
                    before_batch=check_batch,
                )
            with _confirm_stage("CANONICAL", claimed), self._reuse_cursor_connection():
                if self._canonical_position_materializer is not None and productive:
                    client_id = ((inventory.client_id if inventory else None) or "").strip()
                    if not client_id:
                        raise LocalInventoryPackageImportError(
                            LOCAL_CSV_MATERIALIZATION_FAILED,
                            "Inventory client_id is required for import position materialization",
                        )
                    summary = self._canonical_position_materializer.materialize_from_results(
                        productive,
                        client_id=client_id,
                        actor_id=confirmed_by_user_id,
                        batch=True,
                        before_batch=check_batch,
                    )
                    raise_for_canonical_failures(summary)
            with _confirm_stage("MARK_AISLES", claimed), self._atomic_batch():
                check_batch()
                self._mark_package_aisles_processed(claimed, productive)
            with _confirm_stage("FINALIZE", claimed):
                confirmed = self._package_repo.finalize_package_confirmation(
                    package_id=claimed.id,
                    clock_now=self._clock.now,
                    confirmed_by_user_id=confirmed_by_user_id,
                    owner=claim_owner,
                    expected_fencing_version=fencing,
                )
            self._purge_confirmed_staging(confirmed)
            return confirmed, False
        except LocalInventoryPackageImportError as exc:
            self._package_repo.mark_materialization_failed(
                package_id=claimed.id,
                error_code=exc.code,
                clock_now=self._clock.now,
                owner=claim_owner,
                expected_fencing_version=fencing,
                requires_review=exc.code
                in {
                    LOCAL_CSV_CANONICAL_MATERIALIZATION_REJECTED,
                    LOCAL_CSV_REQUIRES_REVIEW,
                    LOCAL_CSV_MATERIALIZATION_EXHAUSTED,
                },
            )
            raise
        except LocalCsvImportError as exc:
            if exc.code == LOCAL_CSV_LEASE_LOST:
                raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc
            self._package_repo.mark_materialization_failed(
                package_id=claimed.id,
                error_code=exc.code,
                clock_now=self._clock.now,
                owner=claim_owner,
                expected_fencing_version=fencing,
                requires_review=exc.code
                in {
                    LOCAL_CSV_CANONICAL_MATERIALIZATION_REJECTED,
                    LOCAL_CSV_REQUIRES_REVIEW,
                    LOCAL_CSV_MATERIALIZATION_EXHAUSTED,
                },
            )
            raise LocalInventoryPackageImportError(exc.code, str(exc)) from exc
        except Exception as exc:
            self._package_repo.mark_materialization_failed(
                package_id=claimed.id,
                error_code="LOCAL_CSV_MATERIALIZATION_FAILED",
                clock_now=self._clock.now,
                owner=claim_owner,
                expected_fencing_version=fencing,
            )
            raise LocalInventoryPackageImportError(
                "LOCAL_CSV_MATERIALIZATION_FAILED",
                "Package materialization failed due to an unexpected error",
            ) from exc

    def _mark_package_aisles_processed(
        self,
        package: LocalInventoryPackage,
        productive: tuple[LocalCsvProductiveResult, ...] | None = None,
    ) -> None:
        now = self._clock.now()
        aisle_ids: set[str] = set()
        if package.aisle_id:
            aisle_ids.add(package.aisle_id)
        results = productive if productive is not None else self._result_writer.list_for_import(
            package.csv_import_id
        )
        for r in results:
            aisle_ids.add(r.aisle_id)
        for aisle_id in aisle_ids:
            aisle = self._aisle_repo.get_by_id(aisle_id)
            if aisle is None:
                continue
            self._materializer.finalize_aisle_after_source_assets_changed(
                aisle=aisle,
                inventory_id=package.inventory_id,
                now=now,
            )
            aisle = self._aisle_repo.get_by_id(aisle_id) or aisle
            self._materializer.mark_aisle_processed_after_local_import(
                aisle=aisle,
                inventory_id=package.inventory_id,
                now=now,
            )

    def _ensure_aisle_positions_from_productive(
        self,
        inventory_id: str,
        package: LocalInventoryPackage,
        productive: tuple[LocalCsvProductiveResult, ...] | None = None,
        *,
        inventory_client_id: str | None = None,
        before_batch: Callable[[], None] | None = None,
    ) -> None:
        if self._position_materializer is None:
            return
        results = productive if productive is not None else self._result_writer.list_for_import(
            package.csv_import_id
        )
        if package.aisle_id is not None:
            results = tuple(r for r in results if r.aisle_id == package.aisle_id)
        if results:
            self._position_materializer.materialize(
                results,
                now=self._clock.now(),
                inventory_client_id=inventory_client_id,
                before_batch=before_batch,
                batch_read_positions=package.status == "MATERIALIZING",
            )

    def _purge_confirmed_staging(self, package: LocalInventoryPackage) -> None:
        if package.status != "CONFIRMED" or not package.staging_dir:
            return
        path = Path(package.staging_dir)
        expected = self._staging_root / package.id
        if path.parent != self._staging_root or path != expected or path.name != package.id:
            return
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except OSError:
            logger.warning("local_inventory_package_confirm staging_cleanup_failed")

    def _assert_staging_files_exist(self, package: LocalInventoryPackage) -> None:
        """Verify staged photo files exist on disk (no storage / DB writes)."""
        for photo in package.photos:
            path = Path(photo.staging_path)
            if not path.is_file():
                raise LocalInventoryPackageImportError(
                    "PACKAGE_STAGING_MISSING",
                    f"Staged photo missing: {photo.file_name}",
                )

    def _stage_source_assets_for_rows(
        self,
        package: LocalInventoryPackage,
        record: LocalCsvImport,
        rows_to_import: tuple[LocalCsvImportRow, ...],
    ) -> dict[str, str]:
        """Persist package photos to storage + source_assets for rows_to_import only.

        Runs outside SQL locks after conflict resolution (PLAN). Returns
        capture_photo_id → source_asset_id.

        Staging policy (PLAN → STAGE → APPLY race):
        - Staged SourceAsset ≠ confirmed productive evidence.
        - Between PLAN unlock and APPLY revalidation, another import may claim the
          same secondary_key; APPLY then marks the row DUPLICATE and omits it from
          productive writes.
        - Assets staged for rows that become non-importable are *recoverable orphans*
          (scoped by upload_batch_id=package.id, unreferenced by
          local_csv_productive_results.source_asset_id). They are NOT deleted here:
          hard delete under concurrency is unsafe; rely on idempotent upload keys for
          retry and on business-data cleanup / a future reaper for unreferenced assets.
        """
        _ = record
        photos_by_capture = {p.capture_photo_id: p for p in package.photos}
        row_by_photo: dict[str, LocalCsvImportRow] = {}
        for row in rows_to_import:
            if row.capture_photo_id in photos_by_capture:
                row_by_photo.setdefault(row.capture_photo_id, row)
        if not row_by_photo:
            return {}
        upload_batch_id = package.id
        now = self._clock.now()

        def store_photo(photo_id: str, row: LocalCsvImportRow) -> SourceAsset:
            photo = photos_by_capture[photo_id]
            path = Path(photo.staging_path)
            if not path.is_file():
                raise LocalInventoryPackageImportError(
                    "PACKAGE_STAGING_MISSING",
                    f"Staged photo missing: {photo.file_name}",
                )
            raw_client_file_id = (photo.client_file_id or photo.capture_photo_id or "").strip()
            upload_client_file_id = fit_source_asset_upload_client_file_id(
                raw_client_file_id,
                stable_key=photo.capture_photo_id,
            )
            with path.open("rb") as handle:
                uploaded = UploadedFile(
                    original_filename=photo.file_name,
                    file_obj=handle,
                    content_type=photo.mime_type or "image/jpeg",
                    client_file_id=upload_client_file_id,
                    upload_batch_id=upload_batch_id,
                    size_bytes=photo.size_bytes,
                    content_sha256=photo.sha256,
                    # Do not set ordered_capture_session_id: mobile session IDs are not
                    # server ordered_capture_sessions rows (FK would fail).
                    sequence_number=photo.sequence_number or row.capture_order,
                )
                return self._materializer.write_source_asset_to_storage(
                    aisle_id=row.aisle_id,
                    uploaded=uploaded,
                    now=now,
                    metadata_json={
                        "local_package_id": package.id,
                        "capture_photo_id": photo.capture_photo_id,
                        "capture_session_id": row.capture_session_id,
                        "asset_variant": photo.asset_variant,
                        "package_photo_sha256": photo.sha256,
                        "content_sha256": photo.sha256,
                        "upload_client_file_id_original": raw_client_file_id or None,
                    },
                    upload_batch_id=upload_batch_id,
                    upload_client_file_id=upload_client_file_id,
                    sequence_number=photo.sequence_number or row.capture_order,
                    sequence_source="CLIENT_ASSIGNED",
                )

        stored_assets: dict[str, SourceAsset] = {}
        asset_ids: dict[str, str] = {}
        try:
            storage_error: Exception | None = None
            with ThreadPoolExecutor(max_workers=4) as executor:
                futures = {
                    photo_id: executor.submit(store_photo, photo_id, row)
                    for photo_id, row in row_by_photo.items()
                }
                for photo_id, future in futures.items():
                    try:
                        stored_assets[photo_id] = future.result()
                    except Exception as exc:
                        if storage_error is None:
                            storage_error = exc
            if storage_error is not None:
                raise storage_error

            resolved = self._materializer.try_save_stored_package_assets(
                list(stored_assets.values())
            )
            for photo_id in row_by_photo:
                asset = stored_assets.pop(photo_id)
                if resolved is not None:
                    asset_ids[photo_id] = resolved[asset.id]
                    if asset_ids[photo_id] != asset.id:
                        self._materializer.discard_stored_source_asset(asset)
                    continue
                try:
                    self._materializer.save_stored_source_asset(asset)
                except DuplicateUploadIdempotencyKeyError:
                    existing = self._materializer.find_by_upload_idempotency_key(
                        aisle_id=asset.aisle_id,
                        upload_batch_id=upload_batch_id,
                        upload_client_file_id=asset.upload_client_file_id or "",
                    )
                    if existing is None:
                        raise
                    asset = existing
                asset_ids[photo_id] = asset.id
        finally:
            for unpersisted in stored_assets.values():
                self._materializer.discard_stored_source_asset(unpersisted)
        return asset_ids

    def _apply_productive_db(
        self,
        record: LocalCsvImport,
        rows_to_import: tuple[LocalCsvImportRow, ...],
        confirmed_by_user_id: str | None,
        *,
        asset_id_by_photo: dict[str, str],
        cursor: SqlCursorLike | None = None,
    ) -> tuple[LocalCsvProductiveResult, ...]:
        """DB-only productive writes inside the shared package/CSV transaction."""
        # Older previews may contain only audit rows, which selection now filters out.
        rows_for_gate = rows_to_import
        if not rows_to_import and all(row.is_audit_only for row in record.rows):
            rows_for_gate = record.rows
        assert_package_csv_rows_ready(rows_for_gate)
        evidence: dict[str, str] = {}
        for row in rows_to_import:
            asset_id = asset_id_by_photo.get(row.capture_photo_id)
            if asset_id is not None:
                evidence[row.id] = asset_id
        return self._result_writer.apply_import(
            record=record,
            rows_to_import=rows_to_import,
            confirmed_by_user_id=confirmed_by_user_id,
            image_evidence_by_import_row_id=evidence,
            cursor=cursor,
        )


class GetLocalInventoryPackage:
    def __init__(
        self, *, package_repo: LocalInventoryPackageRepository, enabled: bool
    ) -> None:
        self._package_repo = package_repo
        self._enabled = enabled

    def execute(self, *, inventory_id: str, package_id: str) -> LocalInventoryPackage:
        if not self._enabled:
            raise LocalInventoryPackageDisabledError()
        record = self._package_repo.get_by_id(package_id)
        if record is None or record.inventory_id != inventory_id:
            raise LocalInventoryPackageImportError(PACKAGE_NOT_FOUND, "Package not found")
        return record


def _empty_csv_from_package(parsed: ParsedLocalInventoryPackage) -> ParsedLocalCsv:
    """Header-only results.csv is valid when RAW events carry the evidence."""
    exported_at_raw = str(parsed.manifest.get("exported_at") or "").strip()
    if exported_at_raw:
        exported_at = datetime.fromisoformat(exported_at_raw.replace("Z", "+00:00"))
        if exported_at.tzinfo is None:
            exported_at = exported_at.replace(tzinfo=timezone.utc)
    else:
        exported_at = datetime.now(timezone.utc)
    device_id = str(parsed.manifest.get("device_id") or "raspberry-scanner")
    schema_version = str(parsed.manifest.get("schema_version") or "1.1")
    return ParsedLocalCsv(
        content_hash=f"sha256:{parsed.csv_checksum_sha256}",
        export_id=parsed.export_id,
        schema_version=schema_version,
        inventory_id=parsed.inventory_id,
        device_id=device_id,
        exported_at=exported_at,
        rows=(),
    )


def _raw_events_from_parsed(
    package_id: str, parsed: ParsedLocalInventoryPackage
) -> tuple[LocalInventoryPackageRawEvent, ...]:
    session_id = parsed.capture_session_id or ""
    events: list[LocalInventoryPackageRawEvent] = []
    for event in parsed.raw_events:
        if not isinstance(event, ParsedRawPhysicalEvent):
            raise LocalInventoryPackageImportError(
                "PACKAGE_RAW_EVENTS_CORRUPT",
                "parsed raw event must be ParsedRawPhysicalEvent",
            )
        events.append(
            LocalInventoryPackageRawEvent(
                id=str(uuid.uuid4()),
                package_id=package_id,
                inventory_id=parsed.inventory_id,
                export_id=parsed.export_id,
                capture_session_id=event.capture_session_id or session_id,
                event_id=event.event_id,
                sequence=event.sequence,
                scanner_sequence=event.scanner_sequence,
                received_at_utc=event.received_at_utc,
                record_type=event.record_type,
                payload_bytes_b64=event.payload_bytes_b64,
                payload_text=event.payload_text,
                payload_utf8_valid=event.payload_utf8_valid,
                payload_sha256=event.payload_sha256,
                transport_kind=event.transport_kind,
                transport_detail=event.transport_detail,
                classification=event.classification,
                accepted=event.accepted,
                capture_photo_id=event.capture_photo_id,
                photo_status=event.photo_status,
                recognition_error=event.recognition_error,
                original_json=event.original_json,
            )
        )
    return tuple(events)
