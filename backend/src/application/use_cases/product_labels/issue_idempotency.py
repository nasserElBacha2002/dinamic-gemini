"""Serialize/deserialize product label mint results for durable idempotency."""

from __future__ import annotations

from datetime import datetime, timezone

from src.application.use_cases.product_labels.issue_product_labels_models import (
    IssuedProductLabelView,
    IssueProductLabelsResult,
)

ISSUE_PRODUCT_LABELS_ACTION = "ISSUE_PRODUCT_LABELS"
_IDEMPOTENCY_STATUS_COMPLETED = "COMPLETED"


def _dt_to_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _dt_from_iso(raw: str) -> datetime:
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def serialize_issue_result(result: IssueProductLabelsResult) -> dict:
    return {
        "status": _IDEMPOTENCY_STATUS_COMPLETED,
        "items": [
            {
                "label_id": item.label_id,
                "internal_code": item.internal_code,
                "quantity": item.quantity,
                "format_version": item.format_version,
                "checksum": item.checksum,
                "payload": item.payload,
                "created_at": _dt_to_iso(item.created_at),
            }
            for item in result.items
        ],
    }


def deserialize_issue_result(payload: dict) -> IssueProductLabelsResult:
    items_raw = payload.get("items")
    if not isinstance(items_raw, list):
        raise ValueError("invalid idempotent response")
    items: list[IssuedProductLabelView] = []
    for raw in items_raw:
        if not isinstance(raw, dict):
            raise ValueError("invalid idempotent item")
        items.append(
            IssuedProductLabelView(
                label_id=str(raw["label_id"]),
                internal_code=str(raw["internal_code"]),
                quantity=int(raw["quantity"]),
                format_version=str(raw["format_version"]),
                checksum=str(raw["checksum"]),
                payload=str(raw["payload"]),
                created_at=_dt_from_iso(str(raw["created_at"])),
            )
        )
    return IssueProductLabelsResult(items=tuple(items))
