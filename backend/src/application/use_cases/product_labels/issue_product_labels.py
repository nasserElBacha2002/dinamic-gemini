"""Mint unique physical product labels (D1) for a client — never recycle label_id."""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from src.infrastructure.repositories.sql_processing_action_idempotency_repository import (
        SqlProcessingActionIdempotencyRepository,
    )

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import (
    IdempotencyInProgressError,
    IdempotencyKeyReusedError,
    ProductLabelIdCollisionError,
    ProductLabelIssueValidationError,
)
from src.application.ports.clock import Clock
from src.application.ports.issued_product_label_repository import (
    IssuedProductLabel,
    IssuedProductLabelRepository,
)
from src.application.ports.label_portal_repositories import LabelPortalAccountRepository
from src.application.ports.repositories import ClientRepository
from src.application.services.image_processing.processing_action_idempotency_service import (
    ProcessingActionIdempotencyService,
)
from src.application.use_cases.client_position_labels.manage import require_client_scope
from src.application.use_cases.label_portal.emit_scope import (
    principal_uses_label_portal_emit_scope,
    require_label_portal_emit_scope,
)
from src.application.use_cases.product_labels.issue_idempotency import (
    ISSUE_PRODUCT_LABELS_ACTION,
    deserialize_issue_result,
    serialize_issue_result,
)
from src.application.use_cases.product_labels.issue_product_labels_models import (
    IssuedProductLabelView,
    IssueProductLabelsResult,
)
from src.auth.label_portal_identity import (
    is_label_portal_db_user_id,
    label_portal_user_row_id,
)
from src.domain.image_processing.processing_action_idempotency import (
    ProcessingActionIdempotencyRecord,
)
from src.domain.product_labels.format import (
    PRODUCT_LABEL_FORMAT_VERSION,
    build_product_label_payload,
    compute_product_label_checksum,
    generate_product_label_id,
)

logger = logging.getLogger(__name__)

_IDEMPOTENCY_ASSET_ID_MAX = 36


def _idempotency_asset_id(*, principal: AccessPrincipal, created_by: str | None) -> str:
    """Fit processing_action_idempotency.asset_id (VARCHAR 36); portal principals use bare user uuid."""
    raw = (principal.actor_id or created_by or "").strip() or "unknown"
    if is_label_portal_db_user_id(raw):
        return label_portal_user_row_id(raw)
    if len(raw) > _IDEMPOTENCY_ASSET_ID_MAX:
        return raw[:_IDEMPOTENCY_ASSET_ID_MAX]
    return raw


_MAX_BATCH = 50
_MAX_ID_ATTEMPTS = 8


@dataclass(frozen=True)
class IssueProductLabelsCommand:
    client_id: str
    internal_code: str
    quantity: int
    principal: AccessPrincipal
    count: int = 1
    created_by: str | None = None
    idempotency_key: str | None = None


class IssueProductLabelsUseCase:
    def __init__(
        self,
        *,
        client_repo: ClientRepository,
        issued_repo: IssuedProductLabelRepository,
        clock: Clock,
        idempotency: ProcessingActionIdempotencyService | None = None,
        label_portal_account_repo: LabelPortalAccountRepository | None = None,
    ) -> None:
        self._client_repo = client_repo
        self._issued_repo = issued_repo
        self._clock = clock
        self._idempotency = idempotency
        self._label_portal_account_repo = label_portal_account_repo

    def _sql_atomic_enabled(self) -> bool:
        from src.infrastructure.repositories.sql_issued_product_label_repository import (
            SqlIssuedProductLabelRepository,
        )
        from src.infrastructure.repositories.sql_processing_action_idempotency_repository import (
            SqlProcessingActionIdempotencyRepository,
        )

        if self._idempotency is None:
            return False
        issued_sql = isinstance(self._issued_repo, SqlIssuedProductLabelRepository)
        idem_repo = getattr(self._idempotency, "_repo", None)
        idem_sql = isinstance(idem_repo, SqlProcessingActionIdempotencyRepository)
        return issued_sql and idem_sql

    def _resolve_sql_idempotent_replay(
        self,
        idem_repo: SqlProcessingActionIdempotencyRepository,
        record: ProcessingActionIdempotencyRecord,
        *,
        wait_for_in_progress: bool = False,
    ) -> IssueProductLabelsResult | None:
        rec = record
        attempts = 40 if wait_for_in_progress else 1
        for attempt in range(attempts):
            existing = idem_repo.get(
                action_type=rec.action_type,
                job_id=rec.job_id,
                asset_id=rec.asset_id,
                idempotency_key=rec.idempotency_key,
            )
            if existing is None:
                return None
            if existing.request_hash != rec.request_hash:
                raise IdempotencyKeyReusedError(
                    "IDEMPOTENCY_KEY_REUSED: same key with different payload"
                )
            stored = existing.response_json or {}
            if existing.status == "COMPLETED" and stored.get("items"):
                return deserialize_issue_result(stored)
            if existing.status == "IN_PROGRESS":
                if wait_for_in_progress and attempt < attempts - 1:
                    time.sleep(0.025)
                    continue
                raise IdempotencyInProgressError(
                    "IDEMPOTENCY_IN_PROGRESS: prior issue request still running"
                )
            return None
        return None

    def _mint_batch_atomic_sql(
        self,
        *,
        command: IssueProductLabelsCommand,
        code: str,
        count: int,
        now: datetime,
        idem_record: ProcessingActionIdempotencyRecord,
    ) -> IssueProductLabelsResult:
        from src.infrastructure.database.sql_transaction import SqlServerTransaction
        from src.infrastructure.repositories.sql_issued_product_label_repository import (
            SqlIssuedProductLabelRepository,
        )
        from src.infrastructure.repositories.sql_processing_action_idempotency_repository import (
            SqlProcessingActionIdempotencyRepository,
        )

        assert self._idempotency is not None
        base_issued = self._issued_repo
        assert isinstance(base_issued, SqlIssuedProductLabelRepository)
        idem_base = self._idempotency._repo
        assert isinstance(idem_base, SqlProcessingActionIdempotencyRepository)
        sql_client = base_issued._client

        pre = self._resolve_sql_idempotent_replay(idem_base, idem_record)
        if pre is not None:
            return pre

        try:
            with SqlServerTransaction(sql_client.connection_string) as txn:
                conn = txn.connection
                issued_repo = SqlIssuedProductLabelRepository(sql_client, connection=conn)
                idem_repo = SqlProcessingActionIdempotencyRepository(sql_client, connection=conn)
                inner = self._resolve_sql_idempotent_replay(idem_repo, idem_record)
                if inner is not None:
                    txn.rollback()
                    return inner
                try:
                    idem_repo.insert(idem_record)
                except IdempotencyKeyReusedError:
                    race = self._resolve_sql_idempotent_replay(
                        idem_repo, idem_record, wait_for_in_progress=True
                    )
                    txn.rollback()
                    if race is not None:
                        return race
                    raise
                result = self._mint_batch(
                    client_id=command.client_id,
                    internal_code=code,
                    quantity=command.quantity,
                    count=count,
                    created_by=command.created_by,
                    created_at=now,
                    issued_repo=issued_repo,
                )
                serialized = serialize_issue_result(result)
                idem_record.response_json = serialized
                idem_record.status = "COMPLETED"
                idem_record.updated_at = now
                idem_repo.update_response(idem_record)
                txn.commit()
            return result
        except IdempotencyKeyReusedError:
            raced = self._resolve_sql_idempotent_replay(
                idem_base, idem_record, wait_for_in_progress=True
            )
            if raced is not None:
                return raced
            raise

    def execute(self, command: IssueProductLabelsCommand) -> IssueProductLabelsResult:
        if principal_uses_label_portal_emit_scope(command.principal):
            repo = self._label_portal_account_repo
            if repo is None:
                from src.application.errors import ClientNotFoundError

                raise ClientNotFoundError(f"Client not found: {command.client_id}")
            require_label_portal_emit_scope(
                account_id=command.client_id,
                principal=command.principal,
                account_repo=repo,
            )
        else:
            require_client_scope(
                client_id=command.client_id,
                principal=command.principal,
                client_repo=self._client_repo,
            )

        code = (command.internal_code or "").strip()
        if not code or "|" in code or len(code) > 48:
            raise ProductLabelIssueValidationError("invalid internal_code")
        if not isinstance(command.quantity, int) or command.quantity < 1 or command.quantity > 99_999_999:
            raise ProductLabelIssueValidationError("invalid quantity")
        count = int(command.count)
        if count < 1 or count > _MAX_BATCH:
            raise ProductLabelIssueValidationError(f"count must be 1..{_MAX_BATCH}")

        now = self._clock.now()
        actor = _idempotency_asset_id(
            principal=command.principal,
            created_by=command.created_by,
        )
        idem_key = (command.idempotency_key or "").strip() or None
        idem_payload = {
            "internal_code": code,
            "quantity": command.quantity,
            "count": count,
        }
        idem_record = None
        use_atomic_sql = self._sql_atomic_enabled()
        if self._idempotency and idem_key:
            begin = self._idempotency.begin(
                action_type=ISSUE_PRODUCT_LABELS_ACTION,
                job_id=command.client_id,
                asset_id=actor,
                idempotency_key=idem_key,
                payload=idem_payload,
                actor=actor,
                now=now,
                insert_persisted=not use_atomic_sql,
            )
            if begin.replay:
                stored = begin.response or {}
                if stored.get("status") == "COMPLETED" and stored.get("items"):
                    return deserialize_issue_result(stored)
                if begin.record is not None and begin.record.status == "IN_PROGRESS":
                    raise IdempotencyInProgressError(
                        "IDEMPOTENCY_IN_PROGRESS: prior issue request still running"
                    )
            idem_record = begin.record

        if use_atomic_sql and self._idempotency and idem_record is not None:
            result = self._mint_batch_atomic_sql(
                command=command,
                code=code,
                count=count,
                now=now,
                idem_record=idem_record,
            )
        else:
            try:
                result = self._mint_batch(
                    client_id=command.client_id,
                    internal_code=code,
                    quantity=command.quantity,
                    count=count,
                    created_by=command.created_by,
                    created_at=now,
                    defer_persist=idem_record is not None,
                )
                if self._idempotency and idem_record is not None:
                    self._idempotency.complete(
                        idem_record,
                        response=serialize_issue_result(result),
                        status="COMPLETED",
                        now=now,
                    )
            except Exception:
                if self._idempotency and idem_record is not None:
                    self._idempotency.abandon_in_progress(idem_record)
                raise
        logger.info(
            "product_label.issued client_id=%s count=%s internal_code=%s",
            command.client_id,
            count,
            code,
        )
        return result

    def _mint_batch(
        self,
        *,
        client_id: str,
        internal_code: str,
        quantity: int,
        count: int,
        created_by: str | None,
        created_at: datetime,
        issued_repo: IssuedProductLabelRepository | None = None,
        defer_persist: bool = False,
    ) -> IssueProductLabelsResult:
        repo = issued_repo or self._issued_repo
        issued: list[IssuedProductLabelView] = []
        pending: list[IssuedProductLabel] = []
        for _ in range(count):
            row = self._mint_one(
                client_id=client_id,
                internal_code=internal_code,
                quantity=quantity,
                created_by=created_by,
                created_at=created_at,
                issued_repo=repo,
                persist=not defer_persist,
            )
            if defer_persist:
                pending.append(row)
            issued.append(
                IssuedProductLabelView(
                    label_id=row.label_id,
                    internal_code=row.internal_code,
                    quantity=row.quantity,
                    format_version=row.format_version,
                    checksum=row.checksum,
                    payload=row.payload,
                    created_at=row.created_at,
                )
            )
        if defer_persist:
            for row in pending:
                repo.save(row)
        return IssueProductLabelsResult(items=tuple(issued))

    def _mint_one(
        self,
        *,
        client_id: str,
        internal_code: str,
        quantity: int,
        created_by: str | None,
        created_at: datetime,
        issued_repo: IssuedProductLabelRepository | None = None,
        persist: bool = True,
    ) -> IssuedProductLabel:
        repo = issued_repo or self._issued_repo
        last_exc: Exception | None = None
        for _attempt in range(_MAX_ID_ATTEMPTS):
            label_id = generate_product_label_id()
            checksum = compute_product_label_checksum(
                label_id=label_id, internal_code=internal_code, quantity=quantity
            )
            payload = build_product_label_payload(
                label_id=label_id, internal_code=internal_code, quantity=quantity
            )
            row = IssuedProductLabel(
                id=str(uuid.uuid4()),
                client_id=client_id,
                label_id=label_id,
                internal_code=internal_code,
                quantity=quantity,
                format_version=PRODUCT_LABEL_FORMAT_VERSION,
                checksum=checksum,
                payload=payload,
                created_at=created_at,
                created_by=created_by,
            )
            try:
                if persist:
                    repo.save(row)
                return row
            except ProductLabelIdCollisionError as exc:
                last_exc = exc
                continue
        raise RuntimeError(
            f"failed to mint unique label_id after {_MAX_ID_ATTEMPTS} attempts: {last_exc}"
        )


__all__ = [
    "IssueProductLabelsCommand",
    "IssueProductLabelsUseCase",
]
