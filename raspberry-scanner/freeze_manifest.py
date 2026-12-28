"""Derive ZIP manifest freeze fields from persisted capture session selection."""

from __future__ import annotations


def freeze_manifest_fields(selection: dict[str, object] | None) -> tuple[str | None, int | None]:
    if not selection:
        return None, None
    inventory_revision = selection.get("capture_inventory_context_revision")
    bundle_revision = selection.get("capture_bundle_revision")
    freeze_id: str | None = None
    if isinstance(inventory_revision, str) and inventory_revision.strip():
        freeze_id = inventory_revision.strip()
    elif isinstance(bundle_revision, str) and bundle_revision.strip():
        freeze_id = bundle_revision.strip()
    generation_raw = selection.get("capture_freeze_generation")
    freeze_generation: int | None
    if isinstance(generation_raw, int) and generation_raw > 0:
        freeze_generation = generation_raw
    elif freeze_id is not None:
        freeze_generation = 1
    else:
        freeze_generation = None
    return freeze_id, freeze_generation
