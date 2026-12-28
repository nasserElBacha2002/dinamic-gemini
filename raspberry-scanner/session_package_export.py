"""Export a finished Raspberry capture session to DINAMIC_LOCAL_AISLE_EXPORT v2 ZIP."""

from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from capture_session_store import CaptureSessionState, CaptureSessionStore, PhotoCaptureRecord
from freeze_manifest import freeze_manifest_fields
from local_csv_rows import LocalCsvBuildResult, build_local_csv_rows
from local_package_contract import (
    CHECKSUM_ALGORITHM,
    LOCAL_CSV_SCHEMA_VERSION,
    PACKAGE_KIND,
    PACKAGE_VERSION,
    RAW_EVENTS_FILENAME,
)
from raw_capture_store import RawCaptureEventStore
from raw_events_export import (
    RawEventsExport,
    RawEventsExportError,
    load_raw_events_export,
    raw_events_manifest_section,
)


class SessionPackageExportError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass(frozen=True)
class ResolvedPhotoAsset:
    record: PhotoCaptureRecord
    file_path: Path
    sha256: str
    size_bytes: int


@dataclass(frozen=True)
class SessionPackageExportResult:
    export_id: str
    exported_at: str
    zip_path: Path
    capture_session_id: str
    package_checksum_sha256: str
    csv_checksum_sha256: str


@dataclass(frozen=True)
class SessionPackageExportContext:
    inventory_id: str
    aisle_id: str
    device_id: str
    aisle_code: str = ""
    client_id: str | None = None
    client_supplier_id: str | None = None
    aisle_provisional: bool = False
    inventory_name: str | None = None
    inventory_provisional: bool = False


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical_photo_descriptor_line(
    *,
    capture_photo_id: str,
    sequence_number: int,
    file_name: str,
    mime_type: str,
    size_bytes: int,
    sha256: str,
    asset_variant: str,
) -> str:
    return ":".join(
        [
            capture_photo_id,
            str(sequence_number),
            file_name,
            mime_type,
            str(size_bytes),
            sha256,
            asset_variant,
        ]
    )


def build_package_content_fingerprint(
    *,
    csv_checksum_sha256: str,
    photos: list[ResolvedPhotoAsset],
    freeze_id: str | None = None,
    freeze_generation: int | None = None,
    raw_events_checksum_sha256: str | None = None,
) -> str:
    sorted_photos = sorted(
        photos,
        key=lambda p: (p.record.sequence_number, p.record.capture_photo_id),
    )
    photo_part = "|".join(
        _canonical_photo_descriptor_line(
            capture_photo_id=photo.record.capture_photo_id,
            sequence_number=photo.record.sequence_number,
            file_name=photo.record.file_name or "",
            mime_type="image/jpeg",
            size_bytes=photo.size_bytes,
            sha256=photo.sha256,
            asset_variant="ORIGINAL",
        )
        for photo in sorted_photos
    )
    parts = [
        f"pkg-v{PACKAGE_VERSION}",
        freeze_id or "",
        str(freeze_generation or ""),
        csv_checksum_sha256,
        photo_part,
    ]
    if raw_events_checksum_sha256:
        parts.append(f"raw:{raw_events_checksum_sha256}")
    payload = "|".join(parts)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _validate_ids(inventory_id: str, aisle_id: str) -> None:
    if not inventory_id.strip():
        raise SessionPackageExportError(
            "EXPORT_INVENTORY_ID_REQUIRED",
            "inventory_id is required",
        )
    if not aisle_id.strip():
        raise SessionPackageExportError(
            "EXPORT_AISLE_ID_REQUIRED",
            "aisle_id is required",
        )


def _load_finished_session(
    store: CaptureSessionStore,
    capture_session_id: str,
) -> CaptureSessionState:
    session = store.load_session(capture_session_id)
    if session is None:
        raise SessionPackageExportError(
            "EXPORT_SESSION_NOT_FOUND",
            f"session not found: {capture_session_id}",
        )
    if session.state not in {"FINISHED", "EXPORT_FAILED"}:
        raise SessionPackageExportError(
            "EXPORT_SESSION_NOT_FINISHED",
            f"session state must be FINISHED or EXPORT_FAILED, got {session.state}",
        )
    return session


def _session_inventory_context(
    session: CaptureSessionState,
) -> tuple[str, str]:
    if not session.inventory_id or not session.aisle_id:
        raise SessionPackageExportError(
            "EXPORT_SESSION_INVENTORY_CONTEXT_MISSING",
            "capture session has no durable inventory_id/aisle_id binding",
        )
    return session.inventory_id, session.aisle_id


def _validate_session_export_context(
    session: CaptureSessionState,
    context: SessionPackageExportContext,
) -> None:
    session_inventory_id, session_aisle_id = _session_inventory_context(session)
    if session_inventory_id != context.inventory_id:
        raise SessionPackageExportError(
            "EXPORT_SESSION_INVENTORY_MISMATCH",
            "export inventory_id does not match capture session",
        )
    if session_aisle_id != context.aisle_id:
        raise SessionPackageExportError(
            "EXPORT_SESSION_AISLE_MISMATCH",
            "export aisle_id does not match capture session",
        )


def _validate_photos_terminal(session: CaptureSessionState) -> None:
    if any(photo.status == "CAPTURING" for photo in session.photos):
        raise SessionPackageExportError(
            "EXPORT_PHOTOS_NOT_TERMINAL",
            "session still has CAPTURING photos",
        )


def _select_export_photos(session: CaptureSessionState) -> list[PhotoCaptureRecord]:
    """Terminal capture rows for CSV (COMPLETE and PHOTO_FAILED)."""
    _validate_photos_terminal(session)
    exportable = [
        photo
        for photo in session.photos
        if photo.status in {"COMPLETE", "PHOTO_FAILED"}
    ]
    capture_ids = [photo.capture_photo_id for photo in exportable]
    if len(capture_ids) != len(set(capture_ids)):
        raise SessionPackageExportError(
            "EXPORT_DUPLICATE_CAPTURE_PHOTO_ID",
            "duplicate capture_photo_id in session",
        )
    sequences = [photo.sequence_number for photo in exportable]
    if len(sequences) != len(set(sequences)):
        raise SessionPackageExportError(
            "EXPORT_DUPLICATE_SEQUENCE_NUMBER",
            "duplicate sequence_number in session",
        )
    return sorted(exportable, key=lambda p: p.sequence_number)


def _missing_photo_timing_summary(
    timing: dict[str, object] | None,
) -> dict[str, object] | None:
    if not timing:
        return None
    keys = (
        "frame_latency_comparable",
        "latency_note",
        "total_latency_ms",
        "total_latency_ms_unavailable",
        "capture_latency_ms",
    )
    summary = {key: timing[key] for key in keys if key in timing}
    return summary or None


def _missing_photo_manifest_entries(
    failed_photos: list[PhotoCaptureRecord],
) -> list[dict[str, object]]:
    entries: list[dict[str, object]] = []
    for photo in failed_photos:
        entry: dict[str, object] = {
            "capture_photo_id": photo.capture_photo_id,
            "sequence_number": photo.sequence_number,
            "reason": "PHOTO_FAILED",
            "error": photo.error or "",
        }
        if photo.association_state:
            entry["association_state"] = photo.association_state
        timing_summary = _missing_photo_timing_summary(photo.photo_timing)
        if timing_summary is not None:
            entry["photo_timing"] = timing_summary
        entries.append(entry)
    return entries


def _resolve_photo_assets(
    session: CaptureSessionState,
    photos_root: Path,
    complete_photos: list[PhotoCaptureRecord],
) -> list[ResolvedPhotoAsset]:
    session_dir = photos_root / session.capture_session_id
    resolved: list[ResolvedPhotoAsset] = []
    for photo in complete_photos:
        if not photo.file_name:
            raise SessionPackageExportError(
                "EXPORT_PHOTO_FILE_NAME_MISSING",
                f"photo {photo.capture_photo_id} missing file_name",
            )
        final_path = (session_dir / photo.file_name).resolve()
        if not final_path.is_file():
            raise SessionPackageExportError(
                "EXPORT_PHOTO_FILE_MISSING",
                f"photo file missing: {photo.file_name}",
            )
        if session_dir.resolve() not in final_path.parents:
            raise SessionPackageExportError(
                "EXPORT_PHOTO_PATH_INVALID",
                f"photo path escapes session directory: {photo.file_name}",
            )
        size_bytes = final_path.stat().st_size
        if photo.photo_size_bytes is not None and photo.photo_size_bytes != size_bytes:
            raise SessionPackageExportError(
                "EXPORT_PHOTO_SIZE_MISMATCH",
                f"stored size mismatch for {photo.file_name}",
            )
        if not photo.photo_sha256:
            raise SessionPackageExportError(
                "EXPORT_PHOTO_SHA_MISSING",
                f"photo {photo.file_name} missing stored sha256",
            )
        actual_sha = _sha256_bytes(final_path.read_bytes())
        if photo.photo_sha256.lower() != actual_sha:
            raise SessionPackageExportError(
                "EXPORT_PHOTO_SHA_MISMATCH",
                f"stored sha256 mismatch for {photo.file_name}",
            )
        resolved.append(
            ResolvedPhotoAsset(
                record=photo,
                file_path=final_path,
                sha256=actual_sha,
                size_bytes=size_bytes,
            )
        )
    return resolved


def _build_manifest(
    *,
    csv_build: LocalCsvBuildResult,
    session: CaptureSessionState,
    context: SessionPackageExportContext,
    photos: list[ResolvedPhotoAsset],
    package_checksum_sha256: str,
    expected_photo_count: int,
    package_status: str,
    missing_photos: list[dict[str, object]],
    raw_events: RawEventsExport | None = None,
    freeze_id: str | None = None,
    freeze_generation: int | None = None,
) -> dict[str, object]:
    photo_entries: list[dict[str, object]] = []
    for asset in photos:
        photo = asset.record
        assert photo.file_name is not None
        entry: dict[str, object] = {
            "capture_photo_id": photo.capture_photo_id,
            "client_file_id": photo.capture_photo_id,
            "sequence_number": photo.sequence_number,
            "file_name": photo.file_name,
            "mime_type": "image/jpeg",
            "size_bytes": asset.size_bytes,
            "sha256": asset.sha256,
            "width": None,
            "height": None,
            "asset_variant": "ORIGINAL",
        }
        if photo.association_state:
            entry["association_state"] = photo.association_state
        if photo.error:
            entry["error"] = photo.error
        if photo.photo_timing is not None:
            entry["photo_timing"] = photo.photo_timing
        photo_entries.append(entry)
    included = len(photo_entries)
    body: dict[str, object] = {
        "schema_version": LOCAL_CSV_SCHEMA_VERSION,
        "package_kind": PACKAGE_KIND,
        "package_version": PACKAGE_VERSION,
        "status": package_status,
        "export_id": csv_build.export_id,
        "exported_at": csv_build.exported_at,
        "inventory_id": context.inventory_id,
        "aisle_id": context.aisle_id,
        "device_id": context.device_id,
        "aisle_code": context.aisle_code or session.aisle_code,
        "capture_session_id": session.capture_session_id,
        "freeze_id": freeze_id,
        "freeze_generation": freeze_generation,
        "row_count": csv_build.row_count,
        "expected_photo_count": expected_photo_count,
        "included_photo_count": included,
        "missing_photos": missing_photos,
        "csv_checksum_sha256": csv_build.csv_checksum_sha256,
        "checksum_sha256": csv_build.csv_checksum_sha256,
        "checksum_algorithm": CHECKSUM_ALGORITHM,
        "package_checksum_sha256": package_checksum_sha256,
        "summary": {
            "photo_count": included,
            "position_event_count": csv_build.position_event_count,
            "product_result_count": csv_build.product_result_count,
            "rejected_detection_count": csv_build.rejected_detection_count,
            "physical_event_count": (
                raw_events.physical_event_count if raw_events is not None else 0
            ),
            "raw_record_count": (
                raw_events.raw_record_count if raw_events is not None else 0
            ),
        },
        "photos": photo_entries,
    }
    if raw_events is not None:
        body["raw_events"] = raw_events_manifest_section(
            raw_events,
            productive_row_count=csv_build.product_result_count,
        )
    if context.client_id:
        body["client_id"] = context.client_id
    if context.client_supplier_id:
        body["client_supplier_id"] = context.client_supplier_id
    if context.aisle_provisional:
        body["aisle_provisional"] = True
    if context.inventory_name:
        body["inventory_name"] = context.inventory_name
    if context.inventory_provisional:
        body["inventory_provisional"] = True
    return body


def _validate_csv_manifest_consistency(
    csv_build: LocalCsvBuildResult,
    photos: list[ResolvedPhotoAsset],
    *,
    missing_capture_photo_ids: frozenset[str],
) -> None:
    photo_ids = {asset.record.capture_photo_id for asset in photos} | missing_capture_photo_ids
    for row in csv_build.rows:
        capture_photo_id = row["capture_photo_id"]
        if capture_photo_id and capture_photo_id not in photo_ids:
            raise SessionPackageExportError(
                "EXPORT_CSV_PHOTO_UNDECLARED",
                f"CSV references undeclared photo {capture_photo_id}",
            )


def _build_zip_file(
    destination: Path,
    csv_text: str,
    manifest: dict[str, object],
    photos: list[ResolvedPhotoAsset],
    raw_events_bytes: bytes | None = None,
) -> None:
    csv_bytes = csv_text.encode("utf-8")
    manifest_bytes = f"{json.dumps(manifest, indent=2, sort_keys=True)}\n".encode("utf-8")
    with zipfile.ZipFile(destination, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("results.csv", csv_bytes)
        zf.writestr("manifest.json", manifest_bytes)
        if raw_events_bytes:
            zf.writestr(RAW_EVENTS_FILENAME, raw_events_bytes)
        for asset in photos:
            assert asset.record.file_name is not None
            zf.write(
                asset.file_path,
                arcname=f"photos/{asset.record.file_name}",
            )


def export_finished_session_package(
    *,
    session_store: CaptureSessionStore,
    photos_root: Path,
    output_directory: Path,
    capture_session_id: str,
    context: SessionPackageExportContext,
    export_id: str | None = None,
    exported_at: str | None = None,
    expected_csv_checksum_sha256: str | None = None,
    expected_package_checksum_sha256: str | None = None,
    raw_event_store: RawCaptureEventStore | None = None,
) -> SessionPackageExportResult:
    _validate_ids(context.inventory_id, context.aisle_id)
    session = _load_finished_session(session_store, capture_session_id)
    _validate_session_export_context(session, context)
    export_photos = _select_export_photos(session)
    complete_photos = [photo for photo in export_photos if photo.status == "COMPLETE"]
    failed_photos = [photo for photo in export_photos if photo.status == "PHOTO_FAILED"]
    expected_photo_count = len(export_photos)
    package_status = "COMPLETE" if not failed_photos else "PARTIAL"
    missing_photos = _missing_photo_manifest_entries(failed_photos)
    photo_assets = _resolve_photo_assets(session, photos_root, complete_photos)
    included_photo_ids = frozenset(photo.capture_photo_id for photo in complete_photos)
    missing_photo_ids = frozenset(photo.capture_photo_id for photo in failed_photos)
    raw_events = _load_raw_events(
        raw_event_store,
        capture_session_id,
        included_photo_ids=included_photo_ids,
        missing_photo_ids=missing_photo_ids,
    )
    if not export_photos and raw_events is None:
        raise SessionPackageExportError(
            "EXPORT_NO_EXPORTABLE_CAPTURES",
            "session has no terminal captures to export",
        )
    try:
        csv_build = build_local_csv_rows(
            session,
            complete_photos=export_photos,
            inventory_id=context.inventory_id,
            aisle_id=context.aisle_id,
            device_id=context.device_id,
            export_id=export_id,
            exported_at=exported_at,
            allow_empty=raw_events is not None,
        )
    except ValueError as exc:
        raise SessionPackageExportError("EXPORT_CSV_BUILD_FAILED", str(exc)) from exc
    if (
        expected_csv_checksum_sha256
        and csv_build.csv_checksum_sha256 != expected_csv_checksum_sha256
    ):
        raise SessionPackageExportError(
            "EXPORT_IDENTITY_CSV_MISMATCH",
            "rebuilt CSV checksum does not match persisted export identity",
        )
    _validate_csv_manifest_consistency(
        csv_build,
        photo_assets,
        missing_capture_photo_ids=frozenset(
            photo.capture_photo_id for photo in failed_photos
        ),
    )
    freeze_id, freeze_generation = freeze_manifest_fields(session.selection)
    package_checksum = build_package_content_fingerprint(
        csv_checksum_sha256=csv_build.csv_checksum_sha256,
        photos=photo_assets,
        freeze_id=freeze_id,
        freeze_generation=freeze_generation,
        raw_events_checksum_sha256=(
            raw_events.checksum_sha256 if raw_events is not None else None
        ),
    )
    if (
        expected_package_checksum_sha256
        and package_checksum != expected_package_checksum_sha256
    ):
        raise SessionPackageExportError(
            "EXPORT_IDENTITY_PACKAGE_MISMATCH",
            "rebuilt package fingerprint does not match persisted export identity",
        )
    manifest = _build_manifest(
        csv_build=csv_build,
        session=session,
        context=context,
        photos=photo_assets,
        package_checksum_sha256=package_checksum,
        expected_photo_count=expected_photo_count,
        package_status=package_status,
        missing_photos=missing_photos,
        raw_events=raw_events,
        freeze_id=freeze_id,
        freeze_generation=freeze_generation,
    )
    output_directory.mkdir(parents=True, exist_ok=True)
    final_name = f"{session.aisle_code}_{csv_build.export_id}.zip"
    final_path = output_directory / final_name
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{final_name}.",
        dir=output_directory,
        suffix=".zip",
    )
    os.close(fd)
    temp_path = Path(temp_name)
    try:
        _build_zip_file(
            temp_path,
            csv_build.csv_text,
            manifest,
            photo_assets,
            raw_events_bytes=raw_events.jsonl_bytes if raw_events is not None else None,
        )
        _validate_zip_with_backend_parser(temp_path.read_bytes())
        os.replace(temp_path, final_path)
        try:
            directory_fd = os.open(output_directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        except OSError:
            pass
    except OSError:
        _safe_unlink(temp_path)
        raise
    finally:
        if temp_path.exists() and temp_path != final_path:
            _safe_unlink(temp_path)

    return SessionPackageExportResult(
        export_id=csv_build.export_id,
        exported_at=csv_build.exported_at,
        zip_path=final_path,
        capture_session_id=session.capture_session_id,
        package_checksum_sha256=package_checksum,
        csv_checksum_sha256=csv_build.csv_checksum_sha256,
    )


def _load_raw_events(
    raw_event_store: RawCaptureEventStore | None,
    capture_session_id: str,
    *,
    included_photo_ids: frozenset[str],
    missing_photo_ids: frozenset[str],
) -> RawEventsExport | None:
    if raw_event_store is None:
        return None
    try:
        return load_raw_events_export(
            raw_event_store,
            capture_session_id,
            included_photo_ids=included_photo_ids,
            missing_photo_ids=missing_photo_ids,
        )
    except RawEventsExportError as exc:
        raise SessionPackageExportError(exc.code, str(exc)) from exc


def _validate_zip_with_backend_parser(zip_bytes: bytes) -> None:
    backend_root = Path(__file__).resolve().parents[1] / "backend"
    if backend_root.is_dir():
        backend_path = str(backend_root)
        if backend_path not in sys.path:
            sys.path.insert(0, backend_path)
    try:
        from src.application.services.local_inventory_package_parser import (
            parse_local_inventory_package,
        )
    except ImportError:
        # Device deploy copies only raspberry-scanner/; still publish the ZIP.
        return
    try:
        parse_local_inventory_package(zip_bytes)
    except Exception as exc:
        raise SessionPackageExportError(
            "EXPORT_PACKAGE_PARSE_FAILED",
            f"backend parser rejected package: {exc}",
        ) from exc


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
