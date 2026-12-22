"""Materialize confirmed local CSV/package productive rows into aisle positions.

Writes legacy-scoped ``Position`` + ``ProductRecord`` rows (``job_id=None``) so
``GET .../positions`` shows import results the same way as pre-multi-run / legacy
pipeline results when ``aisles.operational_job_id`` is unset.

When a row carries ``label_id``, the issued-label registry is used to authorize
SKU/qty when possible. If the registry cannot resolve the label, the CSV/device
values are still materialized with ``needs_review=True`` (no silent drop).
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import datetime

from src.application.ports.client_position_label_repository import ClientPositionLabelRepository
from src.application.ports.inventory_counted_product_label_repository import (
    InventoryCountedProductLabel,
    InventoryCountedProductLabelRepository,
)
from src.application.ports.issued_product_label_repository import IssuedProductLabel
from src.application.ports.repositories import (
    InventoryRepository,
    PositionRepository,
    ProductRecordRepository,
)
from src.application.services.positioning_label_signing import PositioningLabelSigningService
from src.application.services.product_labels.issued_product_label_resolver import (
    IssuedProductLabelResolver,
)
from src.domain.aisle_location.payload import validate_positioning_payload
from src.domain.client_position_label.entities import ClientPositionLabelStatus
from src.domain.local_csv_import.entities import LocalCsvProductiveResult
from src.domain.local_csv_import.sources import INGESTION_SOURCE_DINAMIC_SCANNER_TXT
from src.domain.positions.entities import Position, PositionCreationSource, PositionStatus
from src.domain.product_labels.format import (
    build_product_label_payload,
    parse_product_label_payload,
)
from src.domain.product_labels.processed import ProductLabelOutcomeStatus
from src.domain.products.entities import ProductRecord

logger = logging.getLogger(__name__)


def _norm_hierarchy_text(value: object) -> str:
    return str(value or "").strip().upper()


def _txt_hierarchy_matches_catalog(payload: dict, canonical: dict) -> bool:
    """TXT auto-position requires catalog pallet+side; never invent hierarchy from TXT."""
    cat_pallet = _norm_hierarchy_text(canonical.get("pallet"))
    cat_side = _norm_hierarchy_text(canonical.get("side"))
    if not cat_pallet or not cat_side:
        return False
    txt_pallet = _norm_hierarchy_text(payload.get("pallet"))
    txt_side = _norm_hierarchy_text(payload.get("side"))
    if not txt_pallet or not txt_side:
        return False
    return txt_pallet == cat_pallet and txt_side == cat_side


def _txt_has_position_claim(result: LocalCsvProductiveResult) -> bool:
    return bool(
        (result.position_code or "").strip()
        or (result.position_label_id or "").strip()
        or (result.position_payload_raw or "").strip()
    )

# Stable namespace so re-confirm is idempotent without scanning aisle history.
_LOCAL_CSV_POSITION_NS = uuid.UUID("a7e1c4d2-9b3f-4e8a-91d0-6f2c5b8e4a11")

SUMMARY_IMPORT_ROW_ID = "local_csv_import_row_id"
SUMMARY_PRODUCTIVE_ID = "local_csv_productive_result_id"
SUMMARY_INGESTION_SOURCE = "ingestion_source"

# Position-marker photos are capture context, not inventory line items.
_POSITION_MARKER_SOURCES = frozenset({"LOCAL_POSITION_LABEL"})


def is_inventory_line_result(result: LocalCsvProductiveResult) -> bool:
    """True when the productive row should appear in aisle results as a counted item."""
    source = (result.detection_source or "").strip().upper()
    if source in _POSITION_MARKER_SOURCES:
        return False
    return True


def position_id_for_productive(productive_id: str) -> str:
    return str(uuid.uuid5(_LOCAL_CSV_POSITION_NS, f"local-csv-pos:{productive_id}"))


def product_id_for_productive(productive_id: str) -> str:
    return str(uuid.uuid5(_LOCAL_CSV_POSITION_NS, f"local-csv-prod:{productive_id}"))


def _sku_for(result: LocalCsvProductiveResult) -> str:
    code = (result.internal_code or "").strip()
    return code if code else "UNKNOWN"


def _quantity_for(result: LocalCsvProductiveResult) -> int | None:
    if result.quantity is None:
        return None
    try:
        qty = int(result.quantity)
    except (TypeError, ValueError):
        return None
    if qty < 0:
        return None
    return qty


def _qty_parse_status(qty: int | None, raw_quantity: int | None) -> str:
    if raw_quantity is None:
        return "missing"
    if qty is None:
        return "missing"
    if qty <= 0:
        return "zero"
    return "valid_positive"


def _detected_summary(
    result: LocalCsvProductiveResult,
    *,
    label_registry_status: str | None = None,
    label_authority: str | None = None,
) -> dict:
    position_code = (result.position_code or "").strip() or None
    position_label = (result.position_label_id or "").strip() or None
    # Prefer business position_code (pallet / A04-R-02); fall back to label id.
    business_position = position_code or position_label
    internal = (result.internal_code or "").strip() or None
    qty = _quantity_for(result)
    summary: dict = {
        SUMMARY_IMPORT_ROW_ID: result.import_row_id,
        SUMMARY_PRODUCTIVE_ID: result.id,
        SUMMARY_INGESTION_SOURCE: result.ingestion_source,
        "detection_status": result.detection_status,
        "detection_source": result.detection_source,
        "quantity_status": result.quantity_status,
        "capture_session_id": result.capture_session_id,
        "capture_photo_id": result.capture_photo_id,
        "client_file_id": result.client_file_id,
        "entity_type": "PALLET",
        "entity_uid": f"local_csv:{result.id}",
        "final_quantity": qty,
    }
    if internal:
        summary["internal_code"] = internal
        summary["review_display_label"] = internal
    if business_position:
        summary["position_barcode"] = business_position
        summary["pallet_id"] = business_position
        if not internal:
            summary["review_display_label"] = business_position
    if result.source_asset_id:
        summary["source_image_id"] = result.source_asset_id
        summary["source_asset_id"] = result.source_asset_id
        # Domain TraceabilityStatus.VALID — required for evidence display.
        summary["traceability_status"] = "valid"
        summary["has_valid_evidence"] = True
    if result.capture_order is not None:
        summary["source_image_sequence"] = result.capture_order
    label_id = (result.label_id or "").strip().upper() or None
    if label_id:
        summary["label_id"] = label_id
    position_label_id = (result.position_label_id or "").strip() or None
    if position_label_id:
        summary["position_label_id"] = position_label_id
    if label_registry_status:
        summary["label_registry_status"] = label_registry_status
    if label_authority:
        summary["label_authority"] = label_authority
    return summary


@dataclass(frozen=True)
class _PreparedLine:
    payload_ok: bool
    issued: tuple[str, int] | None
    claim: InventoryCountedProductLabel | None


class LocalCsvPositionMaterializer:
    """Persist aisle-visible Position/ProductRecord rows from productive CSV results."""

    def __init__(
        self,
        *,
        atomic_batch: Callable[[], AbstractContextManager[None]] | None = None,
        position_repo: PositionRepository,
        product_record_repo: ProductRecordRepository,
        counted_product_label_repo: InventoryCountedProductLabelRepository,
        issued_label_resolver: IssuedProductLabelResolver,
        inventory_repo: InventoryRepository | None = None,
        client_position_label_repo: ClientPositionLabelRepository | None = None,
        positioning_signing: PositioningLabelSigningService | None = None,
    ) -> None:
        self._atomic_batch = atomic_batch
        self._position_repo = position_repo
        self._product_record_repo = product_record_repo
        self._counted_product_label_repo = counted_product_label_repo
        self._issued_label_resolver = issued_label_resolver
        self._inventory_repo = inventory_repo
        self._client_position_label_repo = client_position_label_repo
        self._positioning_signing = positioning_signing

    def materialize(
        self,
        results: Sequence[LocalCsvProductiveResult],
        *,
        now: datetime,
        inventory_client_id: str | None = None,
        batch_read_positions: bool = False,
        before_batch: Callable[[], None] | None = None,
    ) -> int:
        """Create or refresh inventory line positions. Returns rows written.

        ``LOCAL_POSITION_LABEL`` (and similar markers) are skipped — they only
        supply ``position_code`` for later product rows and must not appear as items.
        Previously materialized marker rows are retired (status=deleted).
        """
        if batch_read_positions and self._atomic_batch is not None:
            return self._materialize_batches(
                results, now=now, inventory_client_id=inventory_client_id, before_batch=before_batch
            )

        if before_batch is not None:
            before_batch()
        existing_positions: dict[str, Position] | None = None
        if batch_read_positions:
            position_ids = list(dict.fromkeys(position_id_for_productive(row.id) for row in results))
            if len(position_ids) == len(results):
                existing_positions = {}
                # Keep below SQL Server's 2100 parameter limit.
                for offset in range(0, len(position_ids), 1000):
                    existing_positions.update({
                        position.id: position
                        for position in self._position_repo.get_by_ids(
                            position_ids[offset : offset + 1000]
                        )
                    })

        written = 0
        for result in results:
            position_id = position_id_for_productive(result.id)
            existing = (
                existing_positions.get(position_id)
                if existing_positions is not None
                else self._position_repo.get_by_id(position_id)
            )
            if not is_inventory_line_result(result):
                self._retire_marker_row(existing, now=now)
                continue
            if self._write_inventory_line(
                result, existing=existing, now=now, inventory_client_id=inventory_client_id
            ):
                written += 1
        return written

    def _materialize_batches(
        self,
        results: Sequence[LocalCsvProductiveResult],
        *,
        now: datetime,
        inventory_client_id: str | None,
        before_batch: Callable[[], None] | None,
    ) -> int:
        assert self._atomic_batch is not None
        labels = self._issued_label_resolver.preload(
            (row.label_id or "").strip().upper() for row in results if (row.label_id or "").strip()
        )
        clients = {
            inventory_id: self._resolve_inventory_client_id(row, inventory_client_id) or ""
            for inventory_id, row in {row.inventory_id: row for row in results}.items()
        }
        written = 0
        for offset in range(0, len(results), 30):
            batch = results[offset : offset + 30]
            ids = [position_id_for_productive(row.id) for row in batch]
            with self._atomic_batch():
                if before_batch is not None:
                    before_batch()
                positions = {position.id: position for position in self._position_repo.get_by_ids(ids)}
                prepared = [
                    self._prepare_line(row, now=now, client=clients[row.inventory_id], labels=labels)
                    if is_inventory_line_result(row) else None
                    for row in batch
                ]
                claims = [item.claim for item in prepared if item is not None and item.claim is not None]
                claim_many = getattr(self._counted_product_label_repo, "try_claim_many", None)
                won = (
                    set(claim_many(claims)) if claim_many is not None
                    else {claim.id for claim in claims if self._counted_product_label_repo.try_claim(claim)}
                )
                for row, position_id, item in zip(batch, ids, prepared, strict=True):
                    prior = positions.get(position_id)
                    if item is None:
                        self._retire_marker_row(prior, now=now)
                    elif self._write_inventory_line(
                        row, existing=prior, now=now, inventory_client_id=clients[row.inventory_id],
                        prepared=item, claim_won=item.claim is not None and item.claim.id in won,
                    ):
                        written += 1
        return written

    def _prepare_line(
        self,
        row: LocalCsvProductiveResult,
        *,
        now: datetime,
        client: str,
        labels: Mapping[str, IssuedProductLabel],
    ) -> _PreparedLine:
        payload_ok = self._validate_position_payload(row, inventory_client_id=client)
        label_id = (row.label_id or "").strip().upper()
        incomplete = bool((row.internal_code or "").strip()) and _quantity_for(row) is None
        issued = (
            self._resolve_issued_label(row, label_id=label_id, inventory_client_id=client,
                                       preloaded=labels)
            if label_id and not incomplete else None
        )
        claim = self._new_claim(row, label_id, now) if issued is not None else None
        return _PreparedLine(payload_ok, issued, claim)

    @staticmethod
    def _new_claim(
        row: LocalCsvProductiveResult, label_id: str, now: datetime,
    ) -> InventoryCountedProductLabel:
        position_id = position_id_for_productive(row.id)
        return InventoryCountedProductLabel(
            id=str(uuid.uuid4()),
            inventory_id=row.inventory_id,
            aisle_id=row.aisle_id,
            label_id=label_id,
            first_product_record_id=product_id_for_productive(row.id),
            first_source_asset_id=(row.source_asset_id or "").strip() or position_id,
            first_job_id="",
            first_position_id=position_id,
            created_at=now,
        )

    def _resolve_inventory_client_id(
        self,
        result: LocalCsvProductiveResult,
        inventory_client_id: str | None,
    ) -> str | None:
        explicit = (inventory_client_id or "").strip() or None
        if inventory_client_id is not None:
            return explicit
        if self._inventory_repo is None:
            return None
        inventory = self._inventory_repo.get_by_id(result.inventory_id)
        if inventory is None:
            return None
        return (inventory.client_id or "").strip() or None

    def _retire_marker_row(self, existing: Position | None, *, now: datetime) -> None:
        if existing is None:
            return
        if existing.status == PositionStatus.DELETED:
            return
        retired = Position(
            id=existing.id,
            aisle_id=existing.aisle_id,
            status=PositionStatus.DELETED,
            confidence=existing.confidence,
            needs_review=False,
            primary_evidence_id=existing.primary_evidence_id,
            created_at=existing.created_at,
            updated_at=now,
            review_resolution=existing.review_resolution,
            detected_summary_json=existing.detected_summary_json,
            corrected_summary_json=existing.corrected_summary_json,
            corrected_position_code=existing.corrected_position_code,
            job_id=existing.job_id,
            creation_source=existing.creation_source,
        )
        self._position_repo.save(retired)

    def _validate_position_payload(
        self,
        result: LocalCsvProductiveResult,
        *,
        inventory_client_id: str | None,
    ) -> bool:
        """Validate optional positioning payload; fail-closed on invalid structure/HMAC/registry.

        TXT (``DINAMIC_SCANNER_TXT``) does not embed HMAC. Trust is catalog authority:
        ACTIVE label + client scope + pallet/side match against ``canonical_payload``.
        Skipping HMAC for TXT is not a cryptographic accept — hierarchy must still match.
        """
        raw = (result.position_payload_raw or "").strip()
        is_txt = (result.ingestion_source or "").strip() == INGESTION_SOURCE_DINAMIC_SCANNER_TXT
        if not raw:
            # CSV historically allows missing position payload. TXT claiming a position
            # without raw evidence cannot auto-apply position_code.
            if is_txt and _txt_has_position_claim(result):
                logger.warning(
                    "local_csv_position_txt_missing_evidence productive_id=%s "
                    "reason=missing_position_evidence",
                    result.id,
                )
                return False
            return True
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            has_hierarchy = bool(
                (result.position_label_id or "").strip()
                or (result.position_code or "").strip()
            )
            if has_hierarchy and not is_txt:
                # Supplier segmented position evidence from mobile CSV (plain text, not JSON).
                return True
            logger.warning(
                "local_csv_position_payload_invalid productive_id=%s reason=json",
                result.id,
            )
            return False
        try:
            validate_positioning_payload(payload)
        except ValueError as exc:
            logger.warning(
                "local_csv_position_payload_invalid productive_id=%s reason=%s",
                result.id,
                exc,
            )
            return False
        signing = self._positioning_signing
        if signing is not None and signing.can_sign and not is_txt:
            if not signing.verify_payload(payload):
                logger.warning(
                    "local_csv_position_payload_hmac_failed productive_id=%s",
                    result.id,
                )
                return False
        if self._client_position_label_repo is None:
            if is_txt:
                logger.warning(
                    "local_csv_position_txt_requires_catalog productive_id=%s",
                    result.id,
                )
                return False
            return True
        public_id = str(payload.get("label_id") or "").strip()
        if not public_id:
            logger.warning(
                "local_csv_position_label_unknown productive_id=%s reason=missing_label_id",
                result.id,
            )
            return False
        # TXT must resolve by public_identifier only — never treat DB internal id as public.
        if is_txt:
            label = self._client_position_label_repo.get_by_public_identifier(public_id)
            if label is None:
                logger.warning(
                    "local_csv_position_label_unknown productive_id=%s public_id=%s "
                    "reason=unknown_position_label",
                    result.id,
                    public_id,
                )
                return False
            claimed = (result.position_label_id or "").strip()
            if claimed and claimed != label.public_identifier:
                logger.warning(
                    "local_csv_position_txt_label_id_mismatch productive_id=%s "
                    "payload_label_id=%s claimed=%s",
                    result.id,
                    public_id,
                    claimed,
                )
                return False
        else:
            label = self._client_position_label_repo.get_by_public_identifier(public_id)
            if label is None and (result.position_label_id or "").strip():
                label = self._client_position_label_repo.get_by_id(
                    (result.position_label_id or "").strip()
                )
            if label is None:
                logger.warning(
                    "local_csv_position_label_unknown productive_id=%s public_id=%s",
                    result.id,
                    public_id,
                )
                return False
        if label.status != ClientPositionLabelStatus.ACTIVE:
            logger.warning(
                "local_csv_position_label_inactive productive_id=%s label_id=%s",
                result.id,
                label.id,
            )
            return False
        client_id = self._resolve_inventory_client_id(result, inventory_client_id)
        if client_id and (label.client_id or "").strip() != client_id:
            logger.warning(
                "local_csv_position_label_client_mismatch productive_id=%s",
                result.id,
            )
            return False
        if is_txt and not _txt_hierarchy_matches_catalog(
            payload, label.canonical_payload or {}
        ):
            canon = label.canonical_payload or {}
            reason = (
                "catalog_hierarchy_missing"
                if not (
                    _norm_hierarchy_text(canon.get("pallet"))
                    and _norm_hierarchy_text(canon.get("side"))
                )
                else "catalog_hierarchy_mismatch"
            )
            logger.warning(
                "local_csv_position_txt_hierarchy_rejected productive_id=%s "
                "public_id=%s reason=%s txt_pallet=%s txt_side=%s",
                result.id,
                public_id,
                reason,
                payload.get("pallet"),
                payload.get("side"),
            )
            return False
        return True

    def _resolve_issued_label(
        self,
        result: LocalCsvProductiveResult,
        *,
        label_id: str,
        inventory_client_id: str | None,
        preloaded: Mapping[str, IssuedProductLabel] | None = None,
    ) -> tuple[str, int] | None:
        """Return authoritative (sku, qty) when issued registry accepts the row; else None."""
        client_id = self._resolve_inventory_client_id(result, inventory_client_id)
        if not client_id:
            logger.warning(
                "local_csv_label_missing_client productive_id=%s label_id=%s",
                result.id,
                label_id,
            )
            return None
        sku = _sku_for(result)
        qty = _quantity_for(result)
        if sku == "UNKNOWN" or qty is None or qty < 1:
            logger.warning(
                "local_csv_label_fields_invalid productive_id=%s label_id=%s",
                result.id,
                label_id,
            )
            return None
        try:
            raw = build_product_label_payload(
                label_id=label_id, internal_code=sku, quantity=qty
            )
        except ValueError as exc:
            logger.warning(
                "local_csv_label_payload_build_failed productive_id=%s detail=%s",
                result.id,
                exc,
            )
            return None
        parsed = parse_product_label_payload(raw)
        resolved = self._issued_label_resolver.resolve_parsed(
            parsed=parsed, expected_client_id=client_id, preloaded=preloaded
        )
        if resolved.status is not ProductLabelOutcomeStatus.VALID or resolved.product is None:
            logger.warning(
                "local_csv_label_resolve_rejected productive_id=%s label_id=%s status=%s",
                result.id,
                label_id,
                resolved.status.value,
            )
            return None
        auth_sku = (resolved.product.internal_code or "").strip() or sku
        auth_qty = (
            int(resolved.product.quantity)
            if resolved.product.quantity is not None
            else qty
        )
        return auth_sku, auth_qty

    def _materialize_one(
        self,
        result: LocalCsvProductiveResult,
        *,
        now: datetime,
        inventory_client_id: str | None = None,
    ) -> bool:
        return self._write_inventory_line(
            result,
            existing=self._position_repo.get_by_id(position_id_for_productive(result.id)),
            now=now,
            inventory_client_id=inventory_client_id,
        )

    def _write_inventory_line(
        self,
        result: LocalCsvProductiveResult,
        *,
        existing: Position | None,
        now: datetime,
        inventory_client_id: str | None,
        prepared: _PreparedLine | None = None,
        claim_won: bool = False,
    ) -> bool:
        # Invalid positioning payloads must not hide inventory lines from package/CSV
        # imports. Skip enrichment and still materialize the counted row.
        position_payload_ok = (
            prepared.payload_ok if prepared is not None
            else self._validate_position_payload(result, inventory_client_id=inventory_client_id)
        )
        is_txt = (result.ingestion_source or "").strip() == INGESTION_SOURCE_DINAMIC_SCANNER_TXT
        if not position_payload_ok:
            logger.warning(
                "local_csv_position_payload_ignored_for_materialize productive_id=%s "
                "ingestion_source=%s",
                result.id,
                result.ingestion_source,
            )

        position_id = position_id_for_productive(result.id)
        product_id = product_id_for_productive(result.id)
        # Prefer business position_code; fall back to position_label_id when code is empty.
        position_code = (result.position_code or result.position_label_id or "").strip() or None
        # TXT without catalog-consistent hierarchy must not keep adulterated position_code.
        if is_txt and not position_payload_ok:
            position_code = None
        sku = _sku_for(result)
        qty = _quantity_for(result)
        has_product_line = bool((result.internal_code or "").strip())
        needs_review = bool(result.requires_review) or sku == "UNKNOWN"
        if has_product_line and qty is None:
            needs_review = True
        if is_txt and not position_payload_ok:
            needs_review = True
        label_id = (result.label_id or "").strip().upper() or None
        label_registry_status: str | None = None
        label_authority: str | None = None

        created_at = existing.created_at if existing is not None else now

        save_product = True
        # Incomplete lines must not consume the counted-label claim.
        if has_product_line and qty is None:
            save_product = False
            needs_review = True

        if label_id and save_product:
            resolved = (
                prepared.issued if prepared is not None
                else self._resolve_issued_label(
                    result, label_id=label_id, inventory_client_id=inventory_client_id
                )
            )
            if resolved is None:
                # Generic handoff path: device/CSV values remain visible even when the
                # issued-label registry cannot authorize the label_id yet.
                label_registry_status = "unresolved"
                label_authority = "csv_fallback"
                needs_review = True
                logger.warning(
                    "local_csv_label_unresolved_fallback productive_id=%s label_id=%s "
                    "sku=%s qty=%s",
                    result.id,
                    label_id,
                    sku,
                    qty,
                )
            else:
                sku, qty = resolved
                # Keep TXT position-validation failures on review even when D1 resolves.
                needs_review = bool(result.requires_review) or (
                    is_txt and not position_payload_ok
                )
                if qty is None:
                    save_product = False
                    needs_review = True
                    label_registry_status = "ok"
                    label_authority = "issued"
                else:
                    label_registry_status = "ok"
                    label_authority = "issued"
                    claimed = (
                        claim_won if prepared is not None else
                        self._counted_product_label_repo.try_claim(self._new_claim(result, label_id, now))
                    )
                    if not claimed:
                        # Idempotent re-import / cross-row dedupe: never create a second ProductRecord.
                        # Still refresh position when it already exists from the winning claim path.
                        if existing is None:
                            return False
                        save_product = False
        elif label_id and not save_product:
            label_registry_status = "deferred_incomplete"
            label_authority = "pending_quantity"

        # Link the package photo as primary evidence so list ``has_evidence`` is true
        # (canonical view keys has_evidence off primary_evidence_id).
        evidence_asset_id = (result.source_asset_id or "").strip() or None

        summary = _detected_summary(
            result,
            label_registry_status=label_registry_status,
            label_authority=label_authority,
        )
        if not position_payload_ok:
            summary["position_payload_status"] = "ignored_invalid"

        # Never invent detected_quantity=0 from a missing quantity. Keep the
        # position (+ review flag) and skip the product row until qty is known.
        # Explicit quantity 0 remains distinct (qty is not None).
        if has_product_line and qty is None:
            save_product = False
            needs_review = True
            summary["explicit_quantity_missing"] = True
            summary["quantity_status"] = "MISSING"
            summary["missing_fields"] = ["quantity"]
        elif qty is not None:
            summary["quantity_status"] = "PRESENT"

        position = Position(
            id=position_id,
            aisle_id=result.aisle_id,
            status=PositionStatus.DETECTED,
            confidence=1.0,
            needs_review=needs_review,
            primary_evidence_id=evidence_asset_id,
            created_at=created_at,
            updated_at=now,
            review_resolution=None,
            detected_summary_json=summary,
            corrected_summary_json=None,
            corrected_position_code=position_code,
            job_id=None,
            creation_source=PositionCreationSource.AUTOMATIC,
        )
        self._position_repo.save(position)

        if save_product and qty is not None:
            product = ProductRecord(
                id=product_id,
                position_id=position_id,
                sku=sku,
                description=None,
                detected_quantity=qty,
                corrected_quantity=None,
                confidence=1.0,
                created_at=created_at,
                updated_at=now,
                qty_source="local_csv_import",
                qty_inference_reason=None,
                raw_qty=result.quantity,
                qty_parse_status=_qty_parse_status(qty, result.quantity),
                label_id=label_id,
            )
            self._product_record_repo.save(product)
        return True
