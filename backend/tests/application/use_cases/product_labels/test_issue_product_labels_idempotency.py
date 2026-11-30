"""Durable idempotency for product label mint batches (DIN-563 H2)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.application.dto.access_principal import AccessPrincipal
from src.application.errors import IdempotencyKeyReusedError
from src.application.services.image_processing.processing_action_idempotency_service import (
    ProcessingActionIdempotencyService,
)
from src.application.use_cases.product_labels import (
    IssueProductLabelsCommand,
    IssueProductLabelsUseCase,
)
from src.domain.client.entities import Client, ClientStatus
from src.infrastructure.repositories.memory_issued_product_label_repository import (
    MemoryIssuedProductLabelRepository,
)
from src.infrastructure.repositories.memory_processing_action_idempotency_repository import (
    MemoryProcessingActionIdempotencyRepository,
)


class _Clock:
    def __init__(self) -> None:
        self._t = datetime(2026, 3, 1, 12, 0, tzinfo=timezone.utc)

    def now(self) -> datetime:
        return self._t


class _Clients:
    def __init__(self) -> None:
        self._c = Client(
            id="client-1",
            name="Acme",
            status=ClientStatus.ACTIVE,
            created_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )

    def get_by_id(self, client_id: str):
        return self._c if client_id == "client-1" else None


def _platform() -> AccessPrincipal:
    return AccessPrincipal(
        actor_id="labels_portal",
        client_id=None,
        roles=frozenset({"admin"}),
        is_platform=True,
    )


def _use_case() -> IssueProductLabelsUseCase:
    idem = ProcessingActionIdempotencyService(MemoryProcessingActionIdempotencyRepository())
    return IssueProductLabelsUseCase(
        client_repo=_Clients(),
        issued_repo=MemoryIssuedProductLabelRepository(),
        clock=_Clock(),
        idempotency=idem,
    )


def test_idempotent_replay_returns_same_label_ids() -> None:
    uc = _use_case()
    cmd = IssueProductLabelsCommand(
        client_id="client-1",
        internal_code="SKU1",
        quantity=2,
        count=2,
        principal=_platform(),
        idempotency_key="idem-1",
    )
    first = uc.execute(cmd)
    second = uc.execute(cmd)
    assert [i.label_id for i in first.items] == [i.label_id for i in second.items]
    assert len(first.items) == 2


def test_idempotency_key_reused_with_different_payload() -> None:
    uc = _use_case()
    uc.execute(
        IssueProductLabelsCommand(
            client_id="client-1",
            internal_code="SKU1",
            quantity=2,
            count=1,
            principal=_platform(),
            idempotency_key="same-key",
        )
    )
    with pytest.raises(IdempotencyKeyReusedError):
        uc.execute(
            IssueProductLabelsCommand(
                client_id="client-1",
                internal_code="SKU2",
                quantity=2,
                count=1,
                principal=_platform(),
                idempotency_key="same-key",
            )
        )


def test_without_key_mints_new_ids_each_call() -> None:
    uc = _use_case()
    base = IssueProductLabelsCommand(
        client_id="client-1",
        internal_code="SKU1",
        quantity=1,
        count=1,
        principal=_platform(),
    )
    a = uc.execute(base)
    b = uc.execute(base)
    assert a.items[0].label_id != b.items[0].label_id
