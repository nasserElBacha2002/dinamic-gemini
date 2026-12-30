"""SQL persistence of lossless RAW JSONL (skips when SQL Server is unavailable)."""

from __future__ import annotations

import base64
import uuid
from pathlib import Path

import pytest

from src.application.use_cases.inventories.manage_local_inventory_package import (
    ConfirmLocalInventoryPackage,
    PreviewLocalInventoryPackage,
)
from src.database.sqlserver import SqlServerClient
from src.infrastructure.repositories.sql_local_inventory_package_repository import (
    SqlLocalInventoryPackageRepository,
)
from tests.integration.local_inventory_package.test_sql_package_confirm_transaction import (
    _build_stack,
    _csv_bytes,
    _seed_inventory_and_aisle,
)
from tests.support.sql_integration import sql_server_client_or_skip
from tests.support.sql_migration_fixture import ensure_sql_migrations_applied
from tests.support.sqlserver_test_connection import resolved_sqlserver_connection_string_for_tests
from tests.unit.test_din735_raw_package_contract import (
    _build_zip_with_raw,
    _physical_line,
    _raw_jsonl,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def sql_client():
    client = sql_server_client_or_skip(resolved_sqlserver_connection_string_for_tests())
    ensure_sql_migrations_applied(client)
    return client


def _raw_event_count(client: SqlServerClient, *, inventory_id: str, export_id: str) -> int:
    with client.cursor() as cur:
        cur.execute(
            "SELECT COUNT(*) AS n FROM local_inventory_package_raw_events "
            "WHERE inventory_id = ? AND export_id = ?",
            (inventory_id, export_id),
        )
        row = cur.fetchone()
    return int(getattr(row, "n"))


def test_sql_thousand_raw_events_persist_order_and_jsonl_bytes(
    sql_client: SqlServerClient, tmp_path: Path
) -> None:
    inventory_id, aisle_id = _seed_inventory_and_aisle(sql_client)
    export_id = f"export-raw-{uuid.uuid4().hex[:12]}"
    stack = _build_stack(sql_client, staging_root=tmp_path)
    preview = stack["preview"]
    confirm = stack["confirm"]
    package_repo = stack["package_repo"]
    assert isinstance(preview, PreviewLocalInventoryPackage)
    assert isinstance(confirm, ConfirmLocalInventoryPackage)
    assert isinstance(package_repo, SqlLocalInventoryPackageRepository)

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
    csv_bytes = _csv_bytes(
        inventory_id=inventory_id, aisle_id=aisle_id, export_id=export_id
    )
    content = _build_zip_with_raw(
        jsonl=jsonl,
        csv_bytes=csv_bytes,
        inventory_id=inventory_id,
        aisle_id=aisle_id,
        export_id=export_id,
        classification_counts={"ITEM": item_count, "REJECTED": rejected_count},
    )

    packaged = preview.execute(inventory_id=inventory_id, content=content)
    assert packaged.raw_event_count == 1000
    assert [e.event_id for e in packaged.raw_events] == ids
    assert [
        base64.b64decode(e.payload_bytes_b64.encode("ascii")) for e in packaged.raw_events
    ] == payloads
    assert packaged.raw_events_jsonl == jsonl
    assert _raw_event_count(
        sql_client, inventory_id=inventory_id, export_id=export_id
    ) == 1000

    again = preview.execute(inventory_id=inventory_id, content=content)
    assert again.id == packaged.id
    assert _raw_event_count(
        sql_client, inventory_id=inventory_id, export_id=export_id
    ) == 1000

    confirmed, _duplicate = confirm.execute(
        inventory_id=inventory_id,
        export_id=export_id,
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    assert confirmed.raw_events_jsonl == jsonl
    assert [e.event_id for e in confirmed.raw_events] == ids
    assert b'"record_type":"ENRICHMENT"' in confirmed.raw_events_jsonl
    reloaded = package_repo.get_by_id(confirmed.id)
    assert reloaded is not None
    assert reloaded.raw_events_jsonl == jsonl
    assert len(reloaded.raw_events) == 1000

    reconfirmed, re_dup = confirm.execute(
        inventory_id=inventory_id,
        export_id=export_id,
        conflict_policy="SKIP",
        confirmed_by_user_id="user-1",
    )
    assert re_dup is True
    assert len(reconfirmed.raw_events) == 1000
    assert reconfirmed.raw_events_jsonl == jsonl
    assert _raw_event_count(
        sql_client, inventory_id=inventory_id, export_id=export_id
    ) == 1000
