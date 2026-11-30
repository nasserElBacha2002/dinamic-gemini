"""DTOs for physical product label mint (D1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class IssuedProductLabelView:
    label_id: str
    internal_code: str
    quantity: int
    format_version: str
    checksum: str
    payload: str
    created_at: datetime


@dataclass(frozen=True)
class IssueProductLabelsResult:
    items: tuple[IssuedProductLabelView, ...]


__all__ = ["IssueProductLabelsResult", "IssuedProductLabelView"]
