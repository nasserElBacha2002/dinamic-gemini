"""v3 local inventory ZIP package import endpoints."""

from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from starlette.datastructures import UploadFile

from src.api.dependencies import (
    get_confirm_local_inventory_package_use_case,
    get_get_local_inventory_package_use_case,
    get_preview_local_inventory_package_use_case,
)
from src.api.deps.security import require_inventory_client_scope_for_local_package
from src.api.errors.structured_api_http import StructuredApiHttpError
from src.api.schemas.local_csv_import_schemas import (
    LocalCsvImportResponse,
    LocalCsvImportRowResponse,
)
from src.api.schemas.local_inventory_package_schemas import (
    ConfirmLocalInventoryPackageRequest,
    LocalInventoryPackagePhotoResponse,
    LocalInventoryPackageRawEventResponse,
    LocalInventoryPackageResponse,
)
from src.application.dto.access_principal import AccessPrincipal
from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    GetLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.config import load_settings
from src.domain.local_csv_import.entities import LocalCsvImport
from src.domain.local_csv_import.sources import INGESTION_SOURCE_LOCAL_CSV_IMPORT
from src.domain.local_inventory_package.entities import LocalInventoryPackage
from src.domain.local_inventory_package.scanner_metadata import LocalScannerPackageImportMetadata
from src.domain.local_inventory_package.errors import (
    PACKAGE_EXPORT_CONFLICT,
    PACKAGE_IMPORT_DISABLED,
    PACKAGE_NOT_FOUND,
    LocalInventoryPackageDisabledError,
    LocalInventoryPackageImportError,
)

from .local_inventory_package_uploads import (
    CHUNK_BYTES,
    assembled_upload,
    complete_upload,
    init_upload,
    open_upload,
    read_receipt,
    upload_error,
)

router = APIRouter()


def _csv_response(record: LocalCsvImport, *, duplicate: bool = False) -> LocalCsvImportResponse:
    return LocalCsvImportResponse(
        import_id=record.id,
        export_id=record.export_id,
        schema_version=record.schema_version,
        inventory_id=record.inventory_id,
        status=record.status,
        total_rows=record.total_rows,
        valid_rows=record.valid_rows,
        rejected_rows=record.rejected_rows,
        duplicate_rows=record.duplicate_rows,
        duplicate=duplicate,
        created_at=record.created_at,
        confirmed_at=record.confirmed_at,
        confirmed_by_user_id=record.confirmed_by_user_id,
        rows=[
            LocalCsvImportRowResponse(
                row_number=row.row_number,
                aisle_id=row.aisle_id,
                capture_session_id=row.capture_session_id,
                capture_photo_id=row.capture_photo_id,
                client_file_id=row.client_file_id,
                capture_order=row.capture_order,
                captured_at=row.captured_at,
                position_code=row.position_code,
                internal_code=row.internal_code,
                quantity=row.quantity,
                quantity_status=row.quantity_status,
                detection_status=row.detection_status,
                source=row.detection_source,
                ingestion_source=INGESTION_SOURCE_LOCAL_CSV_IMPORT,  # type: ignore[arg-type]
                requires_review=row.requires_review,
                error_code=row.error_code,
                notes=row.notes,
                status=row.status,
                productive_result_id=row.productive_result_id,
                validation_errors=list(row.validation_errors),
                validation_warnings=list(row.validation_warnings),
            )
            for row in record.rows
        ],
    )


def _scanner_import_hints(
    record: LocalInventoryPackage,
) -> tuple[str | None, bool, str | None]:
    csv_import = record.csv_import
    if csv_import is None:
        return None, False, None
    metadata = LocalScannerPackageImportMetadata.from_json(csv_import.source_metadata_json)
    if metadata is None:
        return None, False, None
    return (
        metadata.aisle_code or None,
        bool(metadata.aisle_will_be_created),
        (metadata.client_supplier_id or "").strip() or None,
    )


def _response(
    record: LocalInventoryPackage, *, duplicate: bool = False
) -> LocalInventoryPackageResponse:
    aisle_code, aisle_will_be_created, manifest_client_supplier_id = _scanner_import_hints(record)
    return LocalInventoryPackageResponse(
        package_id=record.id,
        export_id=record.export_id,
        inventory_id=record.inventory_id,
        aisle_code=aisle_code,
        aisle_will_be_created=aisle_will_be_created,
        manifest_client_supplier_id=manifest_client_supplier_id,
        csv_import_id=record.csv_import_id,
        package_kind=record.package_kind,
        package_version=record.package_version,
        status=record.status,
        expected_photo_count=record.expected_photo_count,
        included_photo_count=record.included_photo_count,
        package_checksum_sha256=record.package_checksum_sha256,
        csv_checksum_sha256=record.csv_checksum_sha256,
        aisle_id=record.aisle_id,
        capture_session_id=record.capture_session_id,
        freeze_id=record.freeze_id,
        duplicate=duplicate,
        created_at=record.created_at,
        confirmed_at=record.confirmed_at,
        confirmed_by_user_id=record.confirmed_by_user_id,
        photos=[
            LocalInventoryPackagePhotoResponse(
                capture_photo_id=p.capture_photo_id,
                client_file_id=p.client_file_id,
                sequence_number=p.sequence_number,
                file_name=p.file_name,
                mime_type=p.mime_type,
                size_bytes=p.size_bytes,
                sha256=p.sha256,
                width=p.width,
                height=p.height,
                asset_variant=p.asset_variant,
                source_asset_id=p.source_asset_id,
            )
            for p in record.photos
        ],
        csv_import=_csv_response(record.csv_import) if record.csv_import else None,
        raw_event_count=record.raw_event_count,
        raw_events_checksum_sha256=record.raw_events_checksum_sha256,
        raw_events=[
            LocalInventoryPackageRawEventResponse(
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
            )
            for event in record.raw_events
        ],
    )


def _raise_package_error(exc: LocalInventoryPackageImportError) -> None:
    status = 422
    if exc.code in {
        PACKAGE_IMPORT_DISABLED,
        PACKAGE_NOT_FOUND,
        "INVENTORY_NOT_FOUND",
        "PACKAGE_AISLE_NOT_FOUND",
    }:
        status = 404
    elif exc.code in {PACKAGE_EXPORT_CONFLICT, "LOCAL_CSV_SECONDARY_CONFLICT"}:
        status = 409
    elif exc.code in {"PACKAGE_UNCOMPRESSED_TOO_LARGE", "PACKAGE_FILE_TOO_LARGE"}:
        status = 413
    raise StructuredApiHttpError(status, error_code=exc.code, detail=str(exc)) from exc


async def _read_zip_request(request: Request, max_bytes: int) -> bytes:
    content_type = (request.headers.get("content-type") or "").lower()
    length = request.headers.get("content-length")
    if "multipart/form-data" not in content_type and length:
        try:
            if int(length) > max_bytes:
                raise StructuredApiHttpError(
                    413,
                    error_code="LOCAL_INVENTORY_PACKAGE_TOO_LARGE",
                    detail=f"Package exceeds configured {max_bytes} byte limit",
                )
        except ValueError:
            pass

    if "multipart/form-data" in content_type:
        form = await request.form()
        upload = form.get("file")
        if not isinstance(upload, UploadFile):
            raise StructuredApiHttpError(
                422,
                error_code="LOCAL_INVENTORY_PACKAGE_FILE_REQUIRED",
                detail="multipart field `file` is required",
            )
        content = await upload.read()
    else:
        content = await request.body()

    if len(content) > max_bytes:
        raise StructuredApiHttpError(
            413,
            error_code="LOCAL_INVENTORY_PACKAGE_TOO_LARGE",
            detail=f"Package exceeds configured {max_bytes} byte limit",
        )
    return content


@router.post(
    "/{inventory_id}/local-inventory-packages/preview",
    response_model=LocalInventoryPackageResponse,
    summary="Validate and stage a local inventory ZIP package",
    description=(
        "Accepts multipart field `file` or raw ZIP bytes. Validates manifest.json, "
        "results.csv, and per-photo checksums. Stages CSV import + photo files. "
        "No productive results or source_assets until confirm."
    ),
)
async def preview_local_inventory_package(
    inventory_id: str,
    request: Request,
    _principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
    use_case: PreviewLocalInventoryPackage = Depends(
        get_preview_local_inventory_package_use_case
    ),
) -> LocalInventoryPackageResponse:
    settings = load_settings()
    if not getattr(settings, "server_local_inventory_package_enabled", False):
        _raise_package_error(LocalInventoryPackageDisabledError())
    max_bytes = int(getattr(settings, "server_local_inventory_package_max_bytes", 200 * 1024 * 1024))
    content = await _read_zip_request(request, max_bytes)
    try:
        return _response(use_case.execute(inventory_id=inventory_id, content=content))
    except LocalInventoryPackageDisabledError as exc:
        _raise_package_error(exc)
    except LocalInventoryPackageImportError as exc:
        _raise_package_error(exc)
    raise AssertionError("unreachable")


class InitPackageUploadRequest(BaseModel):
    size_bytes: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    filename: str = Field(min_length=1, max_length=255)


class InitPackageUploadResponse(BaseModel):
    upload_id: str
    chunk_bytes: int


def _upload_configuration() -> tuple[Path, int]:
    settings = load_settings()
    if not getattr(settings, "server_local_inventory_package_enabled", False):
        _raise_package_error(LocalInventoryPackageDisabledError())
    return (
        Path(getattr(settings, "output_dir", "/tmp")) / "local_inventory_packages" / "uploads",
        int(getattr(settings, "server_local_inventory_package_max_bytes", 200 * 1024 * 1024)),
    )


@router.post(
    "/{inventory_id}/local-inventory-packages/uploads/init",
    response_model=InitPackageUploadResponse,
)
def init_local_inventory_package_upload(
    inventory_id: str,
    body: InitPackageUploadRequest,
    principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
) -> InitPackageUploadResponse:
    root, max_bytes = _upload_configuration()
    if body.size_bytes > max_bytes:
        raise upload_error(413, "TOO_LARGE", f"Package exceeds configured {max_bytes} byte limit")
    upload_id = init_upload(
        root,
        inventory_id,
        principal,
        size=body.size_bytes,
        sha256=body.sha256.lower(),
        filename=body.filename,
    )
    return InitPackageUploadResponse(upload_id=upload_id, chunk_bytes=CHUNK_BYTES)


@router.put("/{inventory_id}/local-inventory-packages/uploads/{upload_id}/chunk/{index}")
async def put_local_inventory_package_chunk(
    inventory_id: str,
    upload_id: str,
    index: int,
    request: Request,
    principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
) -> dict[str, int]:
    root, max_bytes = _upload_configuration()
    with open_upload(root, inventory_id, principal, upload_id) as (directory, size, _):
        if size > max_bytes:
            raise upload_error(413, "TOO_LARGE", f"Package exceeds configured {max_bytes} byte limit")
        offset = index * CHUNK_BYTES
        if index < 0 or offset >= size:
            raise upload_error(422, "INVALID_INDEX", "Chunk index is out of range")
        expected = min(CHUNK_BYTES, size - offset)
        destination = directory / f"{index}.chunk"
        temporary = directory / "chunk.tmp"
        received = 0
        digest = hashlib.sha256()
        try:
            with temporary.open("wb") as output:
                async for block in request.stream():
                    received += len(block)
                    if received > expected:
                        raise upload_error(413, "CHUNK_TOO_LARGE", "Chunk exceeds its expected size")
                    output.write(block)
                    digest.update(block)
            if received != expected:
                raise upload_error(422, "CHUNK_SIZE_MISMATCH", "Chunk size does not match")
            receipt = read_receipt(directory)
            if receipt is not None:
                if receipt.chunk_hashes[index] != digest.hexdigest():
                    raise upload_error(409, "CHUNK_CONFLICT", "Chunk already has different bytes")
            elif destination.exists():
                with destination.open("rb") as stored:
                    if hashlib.file_digest(stored, "sha256").digest() != digest.digest():
                        raise upload_error(409, "CHUNK_CONFLICT", "Chunk already has different bytes")
            else:
                temporary.replace(destination)
        finally:
            temporary.unlink(missing_ok=True)
    return {"index": index, "size_bytes": received}


@router.post(
    "/{inventory_id}/local-inventory-packages/uploads/{upload_id}/complete",
    response_model=LocalInventoryPackageResponse,
)
def complete_local_inventory_package_upload(
    inventory_id: str,
    upload_id: str,
    principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
    use_case: PreviewLocalInventoryPackage = Depends(get_preview_local_inventory_package_use_case),
    get_package: GetLocalInventoryPackage = Depends(get_get_local_inventory_package_use_case),
) -> LocalInventoryPackageResponse:
    root, max_bytes = _upload_configuration()
    with open_upload(root, inventory_id, principal, upload_id) as (directory, size, sha256):
        if size > max_bytes:
            raise upload_error(413, "TOO_LARGE", f"Package exceeds configured {max_bytes} byte limit")
        try:
            receipt = read_receipt(directory)
            if receipt is not None:
                return _response(
                    get_package.execute(inventory_id=inventory_id, package_id=receipt.package_id)
                )
            with assembled_upload(directory, size, sha256).open("rb") as content:
                record = use_case.execute(inventory_id=inventory_id, content=content)
            complete_upload(directory, package_id=record.id, size=size)
            return _response(record)
        except LocalInventoryPackageImportError as exc:
            _raise_package_error(exc)
    raise AssertionError("unreachable")


@router.post(
    "/{inventory_id}/local-inventory-packages/confirm",
    response_model=LocalInventoryPackageResponse,
)
def confirm_local_inventory_package(
    inventory_id: str,
    body: ConfirmLocalInventoryPackageRequest,
    principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
    use_case: ConfirmLocalInventoryPackage = Depends(
        get_confirm_local_inventory_package_use_case
    ),
) -> LocalInventoryPackageResponse:
    try:
        record, duplicate = use_case.execute(
            inventory_id=inventory_id,
            export_id=body.export_id,
            conflict_policy=body.conflict_policy,
            confirmed_by_user_id=principal.actor_id or None,
            client_supplier_id=body.client_supplier_id,
        )
        return _response(record, duplicate=duplicate)
    except LocalInventoryPackageImportError as exc:
        _raise_package_error(exc)
    raise AssertionError("unreachable")


@router.get(
    "/{inventory_id}/local-inventory-packages/{package_id}",
    response_model=LocalInventoryPackageResponse,
)
def get_local_inventory_package(
    inventory_id: str,
    package_id: str,
    _principal: AccessPrincipal = Depends(require_inventory_client_scope_for_local_package),
    use_case: GetLocalInventoryPackage = Depends(get_get_local_inventory_package_use_case),
) -> LocalInventoryPackageResponse:
    try:
        return _response(use_case.execute(inventory_id=inventory_id, package_id=package_id))
    except LocalInventoryPackageImportError as exc:
        _raise_package_error(exc)
    raise AssertionError("unreachable")
