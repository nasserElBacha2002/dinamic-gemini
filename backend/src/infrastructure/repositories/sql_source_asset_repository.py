"""
SQL Server implementation of SourceAssetRepository — v3.0 Épica 4.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import pyodbc

from src.application.errors import DuplicateUploadIdempotencyKeyError
from src.application.ports.repositories import SourceAssetRepository
from src.application.ports.rollup_contracts import AisleAssetRollup
from src.database.sqlserver import SqlServerClient
from src.domain.assets.entities import SourceAsset, SourceAssetType
from src.infrastructure.database.sql_batch import (
    can_fast_bind_parameter_sets,
    chunked,
    cursor_executemany,
)
from src.infrastructure.repositories.db_row_text import normalize_db_str, optional_nonempty_db_str
from src.infrastructure.storage.sql_storage_fields import resolved_storage_key_for_row

logger = logging.getLogger(__name__)


def _is_upload_idempotency_key_duplicate(exc: pyodbc.IntegrityError) -> bool:
    """True only for UNIQUE constraint ``UQ_source_assets_aisle_upload_batch_client``.

    Intentionally does **not** treat generic ``source_assets`` + ``duplicate`` messages as
    idempotency races — those can be PK, other unique indexes, or unrelated constraints.
    """
    return "uq_source_assets_aisle_upload_batch_client" in str(exc).lower()


def _is_ordered_sequence_duplicate(exc: pyodbc.IntegrityError) -> bool:
    return "uq_source_assets_ordered_session_sequence" in str(exc).lower()


def _is_ordered_client_file_duplicate(exc: pyodbc.IntegrityError) -> bool:
    return "uq_source_assets_ordered_session_client_file" in str(exc).lower()


_ASSET_SELECT_COLS = """
id, aisle_id, type, original_filename, storage_path,
storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
mime_type, uploaded_at, metadata_json, capture_session_item_id,
upload_batch_id, upload_client_file_id,
ordered_capture_session_id, sequence_number, sequence_source
"""


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is not None:
        return dt
    return dt.replace(tzinfo=timezone.utc)


def _type_from_row(row, asset_id: str = "?") -> SourceAssetType:
    raw = getattr(row, "type", None)
    if raw is None:
        type_str = "photo"
    elif isinstance(raw, str):
        type_str = raw.strip() or "photo"
    else:
        type_str = str(raw).strip() or "photo"
    try:
        return SourceAssetType(type_str)
    except ValueError:
        logger.warning(
            "Invalid source_asset type from DB: %r, using PHOTO for asset_id=%s",
            type_str,
            asset_id,
        )
        return SourceAssetType.PHOTO


def _parse_metadata(raw: object) -> dict[str, Any] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        text = raw.strip()
    else:
        text = str(raw).strip()
    if not text:
        return None
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as e:
        logger.warning("Invalid metadata_json in source_assets: %s", e)
        return None
    if not isinstance(parsed, dict):
        logger.warning("metadata_json root is not an object in source_assets")
        return None
    return parsed


def _row_to_asset(row) -> SourceAsset:
    aid = getattr(row, "id", "")
    uploaded = _ensure_utc(getattr(row, "uploaded_at", None))
    if uploaded is None:
        raise ValueError("source_assets row missing required uploaded_at")
    storage_path = normalize_db_str(getattr(row, "storage_path", None))
    storage_provider_raw = optional_nonempty_db_str(getattr(row, "storage_provider", None))
    storage_key = resolved_storage_key_for_row(
        storage_provider=storage_provider_raw,
        storage_key_raw=getattr(row, "storage_key", None),
        storage_path=storage_path,
    )
    # mime_type: domain/API; content_type: storage metadata (falls back to mime for legacy rows).
    ct = optional_nonempty_db_str(getattr(row, "content_type", None))
    if ct:
        content_type = ct
    else:
        content_type = normalize_db_str(getattr(row, "mime_type", None))
    cap_item = optional_nonempty_db_str(getattr(row, "capture_session_item_id", None))
    upload_batch = optional_nonempty_db_str(getattr(row, "upload_batch_id", None))
    upload_client = optional_nonempty_db_str(getattr(row, "upload_client_file_id", None))
    ordered_session = optional_nonempty_db_str(getattr(row, "ordered_capture_session_id", None))
    seq_raw = getattr(row, "sequence_number", None)
    sequence_number = int(seq_raw) if seq_raw is not None else None
    sequence_source = optional_nonempty_db_str(getattr(row, "sequence_source", None))
    return SourceAsset(
        id=aid,
        aisle_id=normalize_db_str(getattr(row, "aisle_id", None)),
        type=_type_from_row(row, aid),
        original_filename=normalize_db_str(getattr(row, "original_filename", None)),
        storage_path=storage_path,
        mime_type=(normalize_db_str(getattr(row, "mime_type", None)) or "application/octet-stream"),
        uploaded_at=uploaded,
        metadata_json=_parse_metadata(getattr(row, "metadata_json", None)),
        storage_provider=storage_provider_raw,
        storage_bucket=optional_nonempty_db_str(getattr(row, "storage_bucket", None)),
        storage_key=storage_key or None,
        content_type=content_type or None,
        file_size_bytes=getattr(row, "file_size_bytes", None),
        etag=optional_nonempty_db_str(getattr(row, "etag", None)),
        capture_session_item_id=cap_item,
        upload_batch_id=upload_batch,
        upload_client_file_id=upload_client,
        ordered_capture_session_id=ordered_session,
        sequence_number=sequence_number,
        sequence_source=sequence_source,
    )


class SqlSourceAssetRepository(SourceAssetRepository):
    def __init__(self, client: SqlServerClient) -> None:
        self._client = client

    def save(self, asset: SourceAsset) -> None:
        uploaded = _ensure_utc(asset.uploaded_at)
        if uploaded is None:
            raise ValueError("SourceAsset.uploaded_at is required")
        meta_str = (
            json.dumps(asset.metadata_json, ensure_ascii=False) if asset.metadata_json else None
        )
        with self._client.cursor() as cur:
            cur.execute(
                """
                UPDATE source_assets
                SET aisle_id = ?, type = ?, original_filename = ?, storage_path = ?,
                    storage_provider = ?, storage_bucket = ?, storage_key = ?,
                    content_type = ?, file_size_bytes = ?, etag = ?,
                    mime_type = ?, uploaded_at = ?, metadata_json = ?,
                    capture_session_item_id = ?, upload_batch_id = ?, upload_client_file_id = ?,
                    ordered_capture_session_id = ?, sequence_number = ?, sequence_source = ?
                WHERE id = ?
                """,
                (
                    asset.aisle_id,
                    asset.type.value,
                    asset.original_filename,
                    asset.storage_path,
                    asset.storage_provider,
                    asset.storage_bucket,
                    asset.storage_key,
                    asset.content_type,
                    asset.file_size_bytes,
                    asset.etag,
                    asset.mime_type,
                    uploaded,
                    meta_str,
                    asset.capture_session_item_id,
                    asset.upload_batch_id,
                    asset.upload_client_file_id,
                    asset.ordered_capture_session_id,
                    asset.sequence_number,
                    asset.sequence_source,
                    asset.id,
                ),
            )
            if cur.rowcount == 0:
                try:
                    cur.execute(
                        """
                        INSERT INTO source_assets (
                            id, aisle_id, type, original_filename, storage_path,
                            storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                            mime_type, uploaded_at, metadata_json, capture_session_item_id,
                            upload_batch_id, upload_client_file_id,
                            ordered_capture_session_id, sequence_number, sequence_source
                        )
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            asset.id,
                            asset.aisle_id,
                            asset.type.value,
                            asset.original_filename,
                            asset.storage_path,
                            asset.storage_provider,
                            asset.storage_bucket,
                            asset.storage_key,
                            asset.content_type,
                            asset.file_size_bytes,
                            asset.etag,
                            asset.mime_type,
                            uploaded,
                            meta_str,
                            asset.capture_session_item_id,
                            asset.upload_batch_id,
                            asset.upload_client_file_id,
                            asset.ordered_capture_session_id,
                            asset.sequence_number,
                            asset.sequence_source,
                        ),
                    )
                except pyodbc.IntegrityError as exc:
                    if _is_upload_idempotency_key_duplicate(exc):
                        raise DuplicateUploadIdempotencyKeyError(
                            "Duplicate upload idempotency key for this aisle "
                            f"(aisle_id={asset.aisle_id}, upload_batch_id={asset.upload_batch_id}, "
                            f"upload_client_file_id={asset.upload_client_file_id})"
                        ) from exc
                    if _is_ordered_sequence_duplicate(exc):
                        from src.application.errors import OrderedCaptureSessionConflictError

                        raise OrderedCaptureSessionConflictError(
                            "Duplicate ordered capture sequence",
                            code="ORDERED_CAPTURE_SEQUENCE_CONFLICT",
                        ) from exc
                    if _is_ordered_client_file_duplicate(exc):
                        from src.application.errors import OrderedCaptureSessionConflictError

                        raise OrderedCaptureSessionConflictError(
                            "Duplicate client_image_id in ordered capture session",
                            code="ORDERED_CAPTURE_CLIENT_IMAGE_CONFLICT",
                        ) from exc
                    raise

    def try_save_package_assets(self, assets: Sequence[SourceAsset]) -> dict[str, str] | None:
        keys = [
            (asset.id, asset.aisle_id, asset.upload_batch_id, asset.upload_client_file_id)
            for asset in assets
        ]
        if any(not (batch_id and file_id) for _, _, batch_id, file_id in keys):
            raise ValueError("Package assets require upload idempotency keys")
        resolved: dict[str, str] = {}
        try:
            with self._client.cursor() as cur:
                for batch in chunked(keys, 70):
                    values = ", ".join(["(?, ?, ?, ?)"] * len(batch))
                    cur.execute(
                        "SELECT candidate.id AS candidate_id, stored.id AS stored_id "
                        f"FROM (VALUES {values}) AS candidate(id, aisle_id, batch_id, file_id) "
                        "JOIN source_assets AS stored ON stored.aisle_id = candidate.aisle_id "
                        "AND stored.upload_batch_id = candidate.batch_id "
                        "AND stored.upload_client_file_id = candidate.file_id",
                        tuple(value for key in batch for value in key),
                    )
                    resolved.update(
                        (str(row.candidate_id), str(row.stored_id)) for row in cur.fetchall()
                    )
                missing = sorted(
                    (asset for asset in assets if asset.id not in resolved),
                    key=lambda asset: (asset.aisle_id, asset.upload_batch_id or "",
                                       asset.upload_client_file_id or ""),
                )
                for insert_batch in chunked(missing, 70):
                    params = [
                        (
                            asset.id, asset.aisle_id, asset.type.value, asset.original_filename,
                            asset.storage_path, asset.storage_provider, asset.storage_bucket,
                            asset.storage_key, asset.content_type, asset.file_size_bytes,
                            asset.etag, asset.mime_type, _ensure_utc(asset.uploaded_at),
                            json.dumps(asset.metadata_json, ensure_ascii=False)
                            if asset.metadata_json else None,
                            asset.capture_session_item_id, asset.upload_batch_id,
                            asset.upload_client_file_id, asset.ordered_capture_session_id,
                            asset.sequence_number, asset.sequence_source,
                        )
                        for asset in insert_batch
                    ]
                    cursor_executemany(
                        cur,
                        f"INSERT INTO source_assets ({_ASSET_SELECT_COLS}) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        params,
                        operation="package_source_assets.insert",
                        use_fast_executemany=can_fast_bind_parameter_sets(params),
                    )
                resolved.update((asset.id, asset.id) for asset in missing)
        except pyodbc.IntegrityError as exc:
            if _is_upload_idempotency_key_duplicate(exc):
                return None
            raise
        return resolved

    def get_by_id(self, asset_id: str) -> SourceAsset | None:
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, aisle_id, type, original_filename, storage_path,
                       storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                       mime_type, uploaded_at, metadata_json, capture_session_item_id,
                       upload_batch_id, upload_client_file_id,
                       ordered_capture_session_id, sequence_number, sequence_source
                FROM source_assets WHERE id = ?
                """,
                (asset_id,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row_to_asset(row)

    def get_by_ids(self, asset_ids: Sequence[str]) -> dict[str, SourceAsset]:
        ids = tuple(dict.fromkeys(asset_id for asset_id in asset_ids if asset_id))
        if not ids:
            return {}
        placeholders = ",".join("?" * len(ids))
        with self._client.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, aisle_id, type, original_filename, storage_path,
                       storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                       mime_type, uploaded_at, metadata_json, capture_session_item_id,
                       upload_batch_id, upload_client_file_id,
                       ordered_capture_session_id, sequence_number, sequence_source
                FROM source_assets WHERE id IN ({placeholders})
                """,
                ids,
            )
            assets = [_row_to_asset(row) for row in cur.fetchall()]
        return {asset.id: asset for asset in assets}

    def delete_by_id(self, asset_id: str) -> bool:
        with self._client.cursor() as cur:
            cur.execute("DELETE FROM source_assets WHERE id = ?", (asset_id,))
            return cur.rowcount > 0

    def get_by_capture_session_item_id(self, capture_session_item_id: str) -> SourceAsset | None:
        cid = (capture_session_item_id or "").strip()
        if not cid:
            return None
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, aisle_id, type, original_filename, storage_path,
                       storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                       mime_type, uploaded_at, metadata_json, capture_session_item_id,
                       upload_batch_id, upload_client_file_id,
                       ordered_capture_session_id, sequence_number, sequence_source
                FROM source_assets WHERE capture_session_item_id = ?
                """,
                (cid,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row_to_asset(row)

    def get_by_upload_idempotency_key(
        self,
        aisle_id: str,
        upload_batch_id: str,
        upload_client_file_id: str,
    ) -> SourceAsset | None:
        aid = (aisle_id or "").strip()
        batch = (upload_batch_id or "").strip()
        client = (upload_client_file_id or "").strip()
        if not aid or not batch or not client:
            return None
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, aisle_id, type, original_filename, storage_path,
                       storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                       mime_type, uploaded_at, metadata_json, capture_session_item_id,
                       upload_batch_id, upload_client_file_id,
                       ordered_capture_session_id, sequence_number, sequence_source
                FROM source_assets
                WHERE aisle_id = ? AND upload_batch_id = ? AND upload_client_file_id = ?
                """,
                (aid, batch, client),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row_to_asset(row)

    def get_by_ordered_session_and_client_image_id(
        self,
        session_id: str,
        client_image_id: str,
    ) -> SourceAsset | None:
        sid = (session_id or "").strip()
        cid = (client_image_id or "").strip()
        if not sid or not cid:
            return None
        with self._client.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_ASSET_SELECT_COLS}
                FROM source_assets
                WHERE ordered_capture_session_id = ? AND upload_client_file_id = ?
                """,  # nosec B608
                (sid, cid),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row_to_asset(row)

    def get_by_ordered_session_and_sequence(
        self,
        session_id: str,
        sequence_number: int,
    ) -> SourceAsset | None:
        sid = (session_id or "").strip()
        if not sid:
            return None
        with self._client.cursor() as cur:
            cur.execute(
                f"""
                SELECT {_ASSET_SELECT_COLS}
                FROM source_assets
                WHERE ordered_capture_session_id = ? AND sequence_number = ?
                """,  # nosec B608
                (sid, int(sequence_number)),
            )
            row = cur.fetchone()
        if not row:
            return None
        return _row_to_asset(row)

    def list_by_aisle(self, aisle_id: str) -> Sequence[SourceAsset]:
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, aisle_id, type, original_filename, storage_path,
                       storage_provider, storage_bucket, storage_key, content_type, file_size_bytes, etag,
                       mime_type, uploaded_at, metadata_json, capture_session_item_id,
                       upload_batch_id, upload_client_file_id,
                       ordered_capture_session_id, sequence_number, sequence_source
                FROM source_assets WHERE aisle_id = ?
                ORDER BY
                    CASE WHEN sequence_number IS NULL THEN 1 ELSE 0 END ASC,
                    sequence_number ASC,
                    upload_client_file_id ASC,
                    uploaded_at ASC,
                    id ASC
                """,
                (aisle_id,),
            )
            rows = cur.fetchall()
        return [_row_to_asset(row) for row in rows]

    def summarize_assets_for_aisles(self, aisle_ids: Sequence[str]) -> dict[str, AisleAssetRollup]:
        if not aisle_ids:
            return {}
        placeholders = ",".join("?" * len(aisle_ids))
        # IN clause: placeholders only; aisle_ids bound as parameters.
        with self._client.cursor() as cur:
            cur.execute(
                f"""
                SELECT aisle_id, COUNT(*) AS cnt, MAX(uploaded_at) AS max_uploaded
                FROM source_assets
                WHERE aisle_id IN ({placeholders})
                GROUP BY aisle_id
                """,  # nosec B608
                list(aisle_ids),
            )
            rows = cur.fetchall()
        out: dict[str, AisleAssetRollup] = {}
        for row in rows:
            aid = row.aisle_id or ""
            if not aid:
                continue
            cnt = int(getattr(row, "cnt", 0) or 0)
            raw_max = getattr(row, "max_uploaded", None)
            last = _ensure_utc(raw_max) if raw_max is not None else None
            out[aid] = AisleAssetRollup(count=cnt, last_uploaded_at=last)
        return out
