"""SQL integration — atomic mint + idempotency (DIN-563 H7)."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.application.dto.access_principal import AccessPrincipal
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


def _ensure_client(sql_client, client_id: str) -> None:
    now = datetime.now(timezone.utc)
    repo = SqlClientRepository(sql_client)
    if repo.get_by_id(client_id) is not None:
        return
    repo.save(
        Client(
            id=client_id,
            name="SQL Labels Client",
            status=ClientStatus.ACTIVE,
            created_at=now,
            updated_at=now,
        )
    )


def test_sql_idempotent_replay_same_label_id(sql_client) -> None:
    with sql_client.cursor() as cur:
        cur.execute(
            "SELECT 1 FROM sys.tables WHERE name IN ('issued_product_labels', 'processing_action_idempotency')"
        )
        if len(cur.fetchall()) < 2:
            pytest.skip("product label tables missing")

    client_id = "sql-labels-client-1"
    _ensure_client(sql_client, client_id)
    idem_repo = SqlProcessingActionIdempotencyRepository(sql_client)
    idem = ProcessingActionIdempotencyService(idem_repo)
    uc = IssueProductLabelsUseCase(
        client_repo=SqlClientRepository(sql_client),
        issued_repo=SqlIssuedProductLabelRepository(sql_client),
        clock=type("_C", (), {"now": lambda self: datetime.now(timezone.utc)})(),
        idempotency=idem,
    )
    cmd = IssueProductLabelsCommand(
        client_id=client_id,
        internal_code="SQLSKU",
        quantity=7,
        count=2,
        principal=_principal(),
        idempotency_key="sql-atomic-key-1",
    )
    first = uc.execute(cmd)
    second = uc.execute(cmd)
    assert [i.label_id for i in first.items] == [i.label_id for i in second.items]


def test_sql_job_id_asset_id_columns_accepts_client_and_principal(sql_client) -> None:
    """job_id/client_id and asset_id/actor are VARCHAR — no FK to job assets (H7)."""
    with sql_client.cursor() as cur:
        cur.execute(
            """
            SELECT c.name, t.name AS type_name
            FROM sys.columns c
            JOIN sys.types t ON c.user_type_id = t.user_type_id
            WHERE c.object_id = OBJECT_ID('processing_action_idempotency')
              AND c.name IN ('job_id', 'asset_id')
            """
        )
        rows = {str(r[0]): str(r[1]) for r in cur.fetchall()}
    if not rows:
        pytest.skip("processing_action_idempotency missing")
    assert rows.get("job_id", "").lower() in {"varchar", "nvarchar"}
    assert rows.get("asset_id", "").lower() in {"varchar", "nvarchar"}
