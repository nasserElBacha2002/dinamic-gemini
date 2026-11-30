"""Concurrent SQL idempotency for product label mint (DIN-563 H17)."""

from __future__ import annotations

import threading
import uuid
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
from src.infrastructure.repositories.sql_client_repository import SqlClientRepository
from src.infrastructure.repositories.sql_issued_product_label_repository import (
    SqlIssuedProductLabelRepository,
)
from src.infrastructure.repositories.sql_processing_action_idempotency_repository import (
    SqlProcessingActionIdempotencyRepository,
)
from tests.support.sql_integration import sql_server_client_or_skip
from tests.support.sqlserver_test_connection import resolved_sqlserver_connection_string_for_tests

pytestmark = pytest.mark.integration

_RUN_ID = uuid.uuid4().hex[:8]


@pytest.fixture(scope="module")
def sql_client():
    return sql_server_client_or_skip(resolved_sqlserver_connection_string_for_tests())


def _principal() -> AccessPrincipal:
    return AccessPrincipal(
        actor_id="labels_portal",
        client_id=None,
        roles=frozenset({"admin"}),
        is_platform=True,
    )


def _use_case(sql_client) -> IssueProductLabelsUseCase:
    idem_repo = SqlProcessingActionIdempotencyRepository(sql_client)
    idem = ProcessingActionIdempotencyService(idem_repo)
    return IssueProductLabelsUseCase(
        client_repo=SqlClientRepository(sql_client),
        issued_repo=SqlIssuedProductLabelRepository(sql_client),
        clock=type("_C", (), {"now": lambda self: datetime.now(timezone.utc)})(),
        idempotency=idem,
    )


def _ensure_client(sql_client, client_id: str) -> None:
    now = datetime.now(timezone.utc)
    repo = SqlClientRepository(sql_client)
    if repo.get_by_id(client_id) is not None:
        return
    repo.save(
        Client(
            id=client_id,
            name="Concurrent Labels Client",
            status=ClientStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )


def test_concurrent_same_idempotency_key_replays_single_batch(sql_client) -> None:
    with sql_client.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM sys.tables WHERE name IN ('issued_product_labels', 'processing_action_idempotency')"
        )
        if len(cur.fetchall()) < 2:
            pytest.skip("product label tables missing")

    client_id = f"sql-conc-{_RUN_ID}"
    _ensure_client(sql_client, client_id)
    key = f"conc-{_RUN_ID}"
    cmd = IssueProductLabelsCommand(
        client_id=client_id,
        internal_code="CONC1",
        quantity=2,
        count=2,
        principal=_principal(),
        idempotency_key=key,
    )
    results: list = []
    errors: list[BaseException] = []

    def _run() -> None:
        try:
            results.append(_use_case(sql_client).execute(cmd))
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_run)
    t2 = threading.Thread(target=_run)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert len(errors) == 0, errors
    assert len(results) == 2
    ids_a = [i.label_id for i in results[0].items]
    ids_b = [i.label_id for i in results[1].items]
    assert ids_a == ids_b


def test_same_key_different_payload_sql_conflict(sql_client) -> None:
    client_id = f"sql-conflict-{_RUN_ID}"
    _ensure_client(sql_client, client_id)
    key = f"conflict-{_RUN_ID}"
    uc = _use_case(sql_client)
    uc.execute(
        IssueProductLabelsCommand(
            client_id=client_id,
            internal_code="A",
            quantity=1,
            count=1,
            principal=_principal(),
            idempotency_key=key,
        )
    )
    with pytest.raises(IdempotencyKeyReusedError):
        uc.execute(
            IssueProductLabelsCommand(
                client_id=client_id,
                internal_code="B",
                quantity=1,
                count=1,
                principal=_principal(),
                idempotency_key=key,
            )
        )
