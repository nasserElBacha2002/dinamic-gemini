"""DIN-735: lossless RAW ZIP contract, parser integrity, preview/confirm evidence."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.application.services.aisle_source_asset_materializer import AisleSourceAssetMaterializer
from src.application.services.dinamic_scanner_aisle_resolver import DinamicScannerAisleResolver
from src.application.services.inventory_status_reconciler import InventoryStatusReconciler
from src.application.services.local_csv_position_materializer import LocalCsvPositionMaterializer
from src.application.services.local_inventory_package_parser import (
    LocalInventoryPackageError,
    parse_local_inventory_package,
)
from src.application.services.product_labels.issued_product_label_resolver import (
    IssuedProductLabelResolver,
)
from src.application.use_cases.aisles.create_aisle import CreateAisleUseCase
from src.application.use_cases.inventories.manage_local_csv_import import PreviewLocalCsvImport
from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.domain.aisle.entities import Aisle, AisleStatus
from src.domain.inventory.entities import Inventory, InventoryStatus
from src.domain.local_inventory_package.errors import LocalInventoryPackageImportError
from src.infrastructure.repositories.local_csv_inventory_result_writer import (
    MemoryLocalCsvInventoryResultWriter,
)
from src.infrastructure.repositories.memory_aisle_repository import MemoryAisleRepository
from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository
from src.infrastructure.repositories.memory_client_supplier_repository import (
    MemoryClientSupplierRepository,
)
from src.infrastructure.repositories.memory_inventory_counted_product_label_repository import (
    MemoryInventoryCountedProductLabelRepository,
)
from src.infrastructure.repositories.memory_inventory_repository import MemoryInventoryRepository
from src.infrastructure.repositories.memory_issued_product_label_repository import (
    MemoryIssuedProductLabelRepository,
)
from src.infrastructure.repositories.memory_local_csv_import_repository import (
    MemoryLocalCsvImportRepository,
)
from src.infrastructure.repositories.memory_local_inventory_package_repository import (
    MemoryLocalInventoryPackageRepository,
)
from src.infrastructure.repositories.memory_position_repository import MemoryPositionRepository
from src.infrastructure.repositories.memory_product_record_repository import (
    MemoryProductRecordRepository,
)
from src.infrastructure.repositories.memory_source_asset_repository import (
    MemorySourceAssetRepository,
)
from tests.unit.test_local_inventory_package import (
    HEADERS,
    JPEG_BYTES,
    MemoryArtifactStorage,
    _build_zip,
    _csv_bytes,
)

NOW = datetime(2026, 8, 4, 12, 0, tzinfo=timezone.utc)


class FixedClock:
    def now(self) -> datetime:
        return NOW


def _physical_line(
    *,
    event_id: str,
    sequence: int,
    payload: bytes,
    session_id: str = "session-1",
    classification: str | None = None,
    capture_photo_id: str | None = None,
    accepted: bool | None = None,
) -> str:
    utf8_valid = True
    try:
        text = payload.decode("utf-8")
    except UnicodeDecodeError:
        text = None
        utf8_valid = False
    body = {
        "record_type": "PHYSICAL",
        "event_id": event_id,
        "capture_session_id": session_id,
        "device_id": "device-rpi-1",
        "sequence": sequence,
        "scanner_sequence": sequence,
        "received_at_utc": "2026-08-04T09:59:00Z",
        "received_at_monotonic": 1.0,
        "transport_kind": "LINE",
        "transport_detail": None,
        "payload_text": text,
        "payload_bytes_b64": base64.b64encode(payload).decode("ascii"),
        "payload_utf8_valid": utf8_valid,
    }
    lines = [json.dumps(body, ensure_ascii=True, sort_keys=True, separators=(",", ":"))]
    if classification is not None or capture_photo_id is not None:
        enrich = {
            "record_type": "ENRICHMENT",
            "event_id": event_id,
            "capture_session_id": session_id,
            "scanner_sequence": sequence,
            "recorded_at_utc": "2026-08-04T09:59:01Z",
            "accepted": accepted,
            "classification": classification,
            "recognition": {},
            "capture_photo_id": capture_photo_id,
            "recognition_error": None,
        }
        lines.append(
            json.dumps(enrich, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
        )
    return "\n".join(lines)


def _raw_jsonl(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")


def _build_zip_with_raw(
    *,
    jsonl: bytes,
    physical_event_count: int | None = None,
    classification_counts: dict[str, int] | None = None,
    extra_entry: str | None = None,
    corrupt_raw_checksum: bool = False,
    omit_raw_checksum: bool = False,
    empty_raw_checksum: bool = False,
    omit_counts: bool = False,
    omit_classification_counts: bool = False,
    include_photo: bool = True,
    csv_bytes: bytes | None = None,
    missing_photos: list[dict[str, object]] | None = None,
    capture_photo_id: str = "photo-1",
    inventory_id: str = "inventory-1",
    aisle_id: str = "aisle-1",
    export_id: str = "export-pkg-1",
    capture_session_id: str = "session-1",
) -> bytes:
    csv_bytes = csv_bytes if csv_bytes is not None else _csv_bytes()
    file_name = f"0001_{capture_photo_id}.jpg"
    photos = []
    if include_photo:
        photos.append(
            {
                "capture_photo_id": capture_photo_id,
                "client_file_id": capture_photo_id,
                "sequence_number": 1,
                "file_name": file_name,
                "mime_type": "image/jpeg",
                "size_bytes": len(JPEG_BYTES),
                "sha256": hashlib.sha256(JPEG_BYTES).hexdigest(),
                "width": 1,
                "height": 1,
                "asset_variant": "ORIGINAL",
            }
        )
    raw_checksum = hashlib.sha256(jsonl).hexdigest()
    if corrupt_raw_checksum:
        raw_checksum = "0" * 64
    record_count = sum(1 for line in jsonl.decode().splitlines() if line.strip())
    if physical_event_count is None:
        physical_event_count = sum(
            1
            for line in jsonl.decode().splitlines()
            if line.strip() and json.loads(line).get("record_type") in {"PHYSICAL", "TRANSPORT"}
        )
    status = "COMPLETE" if not missing_photos else "PARTIAL"
    expected = len(photos) + (len(missing_photos) if missing_photos else 0)
    raw_section: dict[str, object] = {
        "schema_version": 1,
        "file_name": "raw_events.jsonl",
        "checksum_algorithm": "sha256",
    }
    if empty_raw_checksum:
        raw_section["checksum_sha256"] = ""
    elif not omit_raw_checksum:
        raw_section["checksum_sha256"] = raw_checksum
    if not omit_counts:
        raw_section["physical_event_count"] = physical_event_count
        raw_section["raw_record_count"] = record_count
    if not omit_classification_counts:
        raw_section["classification_counts"] = classification_counts or {}
    manifest = {
        "package_kind": "DINAMIC_LOCAL_AISLE_EXPORT",
        "package_version": 2,
        "status": status,
        "export_id": export_id,
        "inventory_id": inventory_id,
        "aisle_id": aisle_id,
        "capture_session_id": capture_session_id,
        "device_id": "device-rpi-1",
        "freeze_id": "freeze-1",
        "row_count": 1 if csv_bytes else 0,
        "expected_photo_count": expected,
        "included_photo_count": len(photos),
        "missing_photos": missing_photos or [],
        "csv_checksum_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "checksum_sha256": hashlib.sha256(csv_bytes).hexdigest(),
        "package_checksum_sha256": "abc",
        "photos": photos,
        "raw_events": raw_section,
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("results.csv", csv_bytes)
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("raw_events.jsonl", jsonl)
        if include_photo:
            zf.writestr(f"photos/{file_name}", JPEG_BYTES)
        if extra_entry:
            zf.writestr(extra_entry, b"nope")
    return buf.getvalue()


def _preview_stack(tmp_path: Path, inventory_id: str = "inventory-1"):
    inventory_repo = MemoryInventoryRepository()
    aisle_repo = MemoryAisleRepository()
    inventory_repo.save(
        Inventory(
            id=inventory_id,
            name="Inv",
            status=InventoryStatus.DRAFT,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    aisle_repo.save(
        Aisle(
            id="aisle-1",
            inventory_id=inventory_id,
            code="A1",
            status=AisleStatus.CREATED,
            created_at=NOW,
            updated_at=NOW,
        )
    )
    csv_repo = MemoryLocalCsvImportRepository()
    package_repo = MemoryLocalInventoryPackageRepository(csv_import_repo=csv_repo)
    clock = FixedClock()
    csv_preview = PreviewLocalCsvImport(
        inventory_repo=inventory_repo,
        aisle_repo=aisle_repo,
        import_repo=csv_repo,
        clock=clock,
        enabled=True,
    )
    preview = PreviewLocalInventoryPackage(
        inventory_repo=inventory_repo,
        aisle_repo=aisle_repo,
        client_repo=MemoryClientRepository(),
        csv_import_repo=csv_repo,
        package_repo=package_repo,
        csv_preview=csv_preview,
        clock=clock,
        enabled=True,
        staging_root=tmp_path,
    )
    return preview, package_repo, csv_repo, inventory_repo, aisle_repo, clock


def _confirm_for(
    package_repo,
    csv_repo,
    inventory_repo,
    aisle_repo,
    clock,
):
    asset_repo = MemorySourceAssetRepository()
    storage = MemoryArtifactStorage()
    materializer = AisleSourceAssetMaterializer(
        aisle_repo=aisle_repo,
        asset_repo=asset_repo,
        artifact_storage=storage,  # type: ignore[arg-type]
        status_reconciler=InventoryStatusReconciler(
            inventory_repo=inventory_repo,
            aisle_repo=aisle_repo,
            clock=clock,
        ),
    )
    writer = MemoryLocalCsvInventoryResultWriter(
        get_import_status=lambda import_id: (
            None if (rec := csv_repo.get_by_id(import_id)) is None else rec.status
        ),
    )
    position_repo = MemoryPositionRepository()
    supplier_repo = MemoryClientSupplierRepository()
    create_aisle = CreateAisleUseCase(
        inventory_repo=inventory_repo,
        aisle_repo=aisle_repo,
        client_supplier_repo=supplier_repo,
        clock=clock,
        status_reconciler=InventoryStatusReconciler(inventory_repo, aisle_repo, clock),
    )
    confirm = ConfirmLocalInventoryPackage(
        package_repo=package_repo,
        csv_import_repo=csv_repo,
        result_writer=writer,
        materializer=materializer,
        aisle_repo=aisle_repo,
        inventory_repo=inventory_repo,
        aisle_resolver=DinamicScannerAisleResolver(
            inventory_repo=inventory_repo,
            aisle_repo=aisle_repo,
            client_supplier_repo=supplier_repo,
            create_aisle=create_aisle,
        ),
        clock=clock,
        enabled=True,
        position_materializer=LocalCsvPositionMaterializer(
            position_repo=position_repo,
            product_record_repo=MemoryProductRecordRepository(),
            counted_product_label_repo=MemoryInventoryCountedProductLabelRepository(),
            issued_label_resolver=IssuedProductLabelResolver(
                issued_repo=MemoryIssuedProductLabelRepository()
            ),
            inventory_repo=inventory_repo,
        ),
    )
    return confirm, writer, position_repo


def test_legacy_zip_without_raw_still_parses() -> None:
    parsed = parse_local_inventory_package(_build_zip())
    assert parsed.raw_physical_event_count == 0
    assert parsed.raw_events == ()


def test_parse_preserves_repeated_payloads_and_order() -> None:
    event_a = str(uuid.uuid4())
    event_b = str(uuid.uuid4())
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=event_a,
                sequence=1,
                payload=b"SKU-1",
                classification="ITEM",
                capture_photo_id="photo-1",
                accepted=True,
            ),
            _physical_line(
                event_id=event_b,
                sequence=2,
                payload=b"SKU-1",
                classification="ITEM",
                capture_photo_id="photo-1",
                accepted=True,
            ),
        ]
    )
    parsed = parse_local_inventory_package(
        _build_zip_with_raw(jsonl=jsonl, classification_counts={"ITEM": 2})
    )
    assert parsed.raw_physical_event_count == 2
    assert [e.payload_bytes for e in parsed.raw_events] == [b"SKU-1", b"SKU-1"]
    assert [e.event_id for e in parsed.raw_events] == [event_a, event_b]
    assert [e.sequence for e in parsed.raw_events] == [1, 2]


def test_parse_keeps_rejected_and_ambiguous() -> None:
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=str(uuid.uuid4()),
                sequence=1,
                payload=b"REJECT-1",
                classification="REJECTED",
                accepted=False,
            ),
            _physical_line(
                event_id=str(uuid.uuid4()),
                sequence=2,
                payload=b"AMBIG-1",
                classification="AMBIGUOUS",
                accepted=False,
            ),
        ]
    )
    parsed = parse_local_inventory_package(
        _build_zip_with_raw(
            jsonl=jsonl,
            include_photo=True,
            classification_counts={"REJECTED": 1, "AMBIGUOUS": 1},
        )
    )
    assert {e.classification for e in parsed.raw_events} == {"REJECTED", "AMBIGUOUS"}


def test_parse_rejects_checksum_mismatch() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, corrupt_raw_checksum=True)
        )
    assert exc.value.code == "PACKAGE_RAW_EVENTS_CHECKSUM_MISMATCH"


def test_parse_rejects_absent_raw_checksum() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, omit_raw_checksum=True)
        )
    assert exc.value.code == "PACKAGE_MANIFEST_INVALID"


def test_parse_rejects_empty_raw_checksum() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, empty_raw_checksum=True)
        )
    assert exc.value.code == "PACKAGE_MANIFEST_INVALID"


def test_parse_rejects_altered_jsonl_when_checksum_omitted() -> None:
    altered = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"TAMPER")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=altered, omit_raw_checksum=True)
        )
    assert exc.value.code in {
        "PACKAGE_MANIFEST_INVALID",
        "PACKAGE_RAW_EVENTS_CHECKSUM_MISMATCH",
    }


def test_parse_rejects_absent_counts() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(_build_zip_with_raw(jsonl=jsonl, omit_counts=True))
    assert exc.value.code == "PACKAGE_MANIFEST_INVALID"


def test_parse_rejects_absent_classification_counts() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, omit_classification_counts=True)
        )
    assert exc.value.code == "PACKAGE_MANIFEST_INVALID"


def test_parse_rejects_duplicate_enrichment() -> None:
    event_id = str(uuid.uuid4())
    physical = _physical_line(
        event_id=event_id,
        sequence=1,
        payload=b"SKU",
        classification="ITEM",
        capture_photo_id="photo-1",
        accepted=True,
    )
    extra = json.dumps(
        {
            "record_type": "ENRICHMENT",
            "event_id": event_id,
            "capture_session_id": "session-1",
            "classification": "ITEM",
            "accepted": True,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )
    jsonl = (physical + "\n" + extra + "\n").encode("utf-8")
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, classification_counts={"ITEM": 1})
        )
    assert exc.value.code == "PACKAGE_RAW_EVENT_DUPLICATE"


def test_parse_rejects_physical_without_payload_bytes_b64() -> None:
    event_id = str(uuid.uuid4())
    body = {
        "record_type": "PHYSICAL",
        "event_id": event_id,
        "capture_session_id": "session-1",
        "device_id": "device-rpi-1",
        "sequence": 1,
        "received_at_utc": "2026-08-04T09:59:00Z",
        "payload_text": "SKU",
        "payload_utf8_valid": True,
    }
    jsonl = (json.dumps(body, separators=(",", ":")) + "\n").encode("utf-8")
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(_build_zip_with_raw(jsonl=jsonl))
    assert exc.value.code == "PACKAGE_RAW_EVENT_PAYLOAD_INVALID"


def test_parse_rejects_undeclared_entry() -> None:
    jsonl = _raw_jsonl(
        [_physical_line(event_id=str(uuid.uuid4()), sequence=1, payload=b"SKU")]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(
            _build_zip_with_raw(jsonl=jsonl, extra_entry="notes.txt")
        )
    assert exc.value.code == "PACKAGE_UNDECLARED_ENTRY"


def test_parse_rejects_session_mismatch() -> None:
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=str(uuid.uuid4()),
                sequence=1,
                payload=b"SKU",
                session_id="other-session",
            )
        ]
    )
    with pytest.raises(LocalInventoryPackageError) as exc:
        parse_local_inventory_package(_build_zip_with_raw(jsonl=jsonl))
    assert exc.value.code == "PACKAGE_RAW_EVENT_SESSION_MISMATCH"


def test_preview_persists_raw_and_confirm_is_idempotent(tmp_path: Path) -> None:
    event_id = str(uuid.uuid4())
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=event_id,
                sequence=1,
                payload=b"SKU-1",
                classification="ITEM",
                capture_photo_id="photo-1",
                accepted=True,
            )
        ]
    )
    content = _build_zip_with_raw(jsonl=jsonl, classification_counts={"ITEM": 1})
    preview, package_repo, csv_repo, inventory_repo, aisle_repo, clock = _preview_stack(
        tmp_path
    )
    first = preview.execute(inventory_id="inventory-1", content=content)
    second = preview.execute(inventory_id="inventory-1", content=content)
    assert first.id == second.id
    assert first.raw_event_count == 1
    assert first.raw_events[0].payload_bytes_b64 == base64.b64encode(b"SKU-1").decode(
        "ascii"
    )
    confirm, writer, _positions = _confirm_for(
        package_repo, csv_repo, inventory_repo, aisle_repo, clock
    )
    confirmed, duplicate = confirm.execute(
        inventory_id="inventory-1",
        export_id="export-pkg-1",
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    assert duplicate is False
    again, again_dup = confirm.execute(
        inventory_id="inventory-1",
        export_id="export-pkg-1",
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    assert again_dup is True
    assert again.id == confirmed.id
    assert len(again.raw_events) == 1
    assert confirmed.raw_events_jsonl == jsonl
    assert again.raw_events_jsonl == jsonl
    assert b'"record_type":"ENRICHMENT"' in confirmed.raw_events_jsonl
    assert len(again.raw_events) == len(confirmed.raw_events)
    assert len(writer.list_for_inventory("inventory-1")) == 1


def test_rejected_only_with_raw_previews_but_confirm_stays_gated(tmp_path: Path) -> None:
    event_id = str(uuid.uuid4())
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=event_id,
                sequence=1,
                payload=b"REJECT-1",
                classification="REJECTED",
                accepted=False,
            )
        ]
    )
    product = next(csv.DictReader(io.StringIO(_csv_bytes().decode())))
    rejected = {
        **product,
        "internal_code": "bad-label",
        "quantity": "",
        "quantity_status": "NOT_APPLICABLE",
        "detection_status": "REJECTED",
        "requires_review": "true",
        "source": "LOCAL_CODE_SCAN",
    }
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=HEADERS, lineterminator="\r\n")
    writer.writeheader()
    writer.writerow(rejected)
    csv_bytes = output.getvalue().encode()
    content = _build_zip_with_raw(
        jsonl=jsonl,
        csv_bytes=csv_bytes,
        include_photo=False,
        classification_counts={"REJECTED": 1},
    )
    preview, package_repo, csv_repo, inventory_repo, aisle_repo, clock = _preview_stack(
        tmp_path
    )
    packaged = preview.execute(inventory_id="inventory-1", content=content)
    assert packaged.status == "PREVIEWED"
    assert packaged.raw_event_count == 1
    confirm, writer_mem, positions = _confirm_for(
        package_repo, csv_repo, inventory_repo, aisle_repo, clock
    )
    with pytest.raises(LocalInventoryPackageImportError) as exc:
        confirm.execute(
            inventory_id="inventory-1",
            export_id="export-pkg-1",
            conflict_policy="SKIP",
            confirmed_by_user_id="user-1",
        )
    assert exc.value.code == "PACKAGE_NO_PRODUCTIVE_ROWS"
    assert not writer_mem.list_for_inventory("inventory-1")
    assert not positions.list_by_aisle("aisle-1", job_id=None)


def test_inventory_isolation_of_raw_events(tmp_path: Path) -> None:
    event_id = str(uuid.uuid4())
    jsonl = _raw_jsonl(
        [
            _physical_line(
                event_id=event_id,
                sequence=1,
                payload=b"SKU-1",
                classification="ITEM",
                capture_photo_id="photo-1",
                accepted=True,
            )
        ]
    )
    content = _build_zip_with_raw(jsonl=jsonl, classification_counts={"ITEM": 1})
    preview_a, repo_a, *_ = _preview_stack(tmp_path / "a", inventory_id="inventory-1")
    preview_b, repo_b, *rest_b = _preview_stack(tmp_path / "b", inventory_id="inventory-2")
    # second stack uses aisle-1 bound to inventory-2; rebuild zip inventory_id via parser path check
    packaged_a = preview_a.execute(inventory_id="inventory-1", content=content)
    assert packaged_a.raw_event_count == 1
    with pytest.raises(LocalInventoryPackageImportError) as exc:
        preview_b.execute(inventory_id="inventory-2", content=content)
    assert exc.value.code == "LOCAL_INVENTORY_PACKAGE_INVENTORY_MISMATCH"
    assert repo_b.get_by_export_id(inventory_id="inventory-2", export_id="export-pkg-1") is None
    _ = rest_b


def test_thousand_raw_events_preview_preserves_identity(tmp_path: Path) -> None:
    payloads: list[bytes] = []
    lines: list[str] = []
    ids: list[str] = []
    for index in range(1000):
        payload = f"SKU-{index:04d}".encode()
        if index % 5 == 0:
            payload = b"SKU-0000"
        payloads.append(payload)
        event_id = str(uuid.uuid4())
        ids.append(event_id)
        classification = "ITEM" if index % 7 else "REJECTED"
        lines.append(
            _physical_line(
                event_id=event_id,
                sequence=index + 1,
                payload=payload,
                classification=classification,
                capture_photo_id="photo-1" if classification == "ITEM" else None,
                accepted=classification == "ITEM",
            )
        )
    jsonl = _raw_jsonl(lines)
    item_count = sum(1 for i in range(1000) if i % 7)
    rejected_count = 1000 - item_count
    content = _build_zip_with_raw(
        jsonl=jsonl,
        classification_counts={"ITEM": item_count, "REJECTED": rejected_count},
    )
    parsed = parse_local_inventory_package(content)
    assert parsed.raw_physical_event_count == 1000
    assert [e.event_id for e in parsed.raw_events] == ids
    assert [e.payload_bytes for e in parsed.raw_events] == payloads
    assert [e.sequence for e in parsed.raw_events] == list(range(1, 1001))
    preview, package_repo, csv_repo, inventory_repo, aisle_repo, clock = _preview_stack(
        tmp_path
    )
    packaged = preview.execute(inventory_id="inventory-1", content=content)
    assert packaged.raw_event_count == 1000
    assert [e.event_id for e in packaged.raw_events] == ids
    assert [
        base64.b64decode(e.payload_bytes_b64.encode("ascii")) for e in packaged.raw_events
    ] == payloads
    assert packaged.raw_events_jsonl == jsonl
    again = preview.execute(inventory_id="inventory-1", content=content)
    assert again.id == packaged.id
    assert again.raw_event_count == 1000
    assert len(again.raw_events) == 1000
    confirm, writer, _positions = _confirm_for(
        package_repo, csv_repo, inventory_repo, aisle_repo, clock
    )
    confirmed, _ = confirm.execute(
        inventory_id="inventory-1",
        export_id="export-pkg-1",
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    productive = writer.list_for_inventory("inventory-1")
    assert len(productive) < 1000
    assert len(confirmed.raw_events) == 1000
    assert confirmed.raw_events_jsonl == jsonl
    reconfirmed, re_dup = confirm.execute(
        inventory_id="inventory-1",
        export_id="export-pkg-1",
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    assert re_dup is True
    assert len(reconfirmed.raw_events) == 1000
    assert reconfirmed.raw_events_jsonl == jsonl
    assert len(writer.list_for_inventory("inventory-1")) == len(productive)
