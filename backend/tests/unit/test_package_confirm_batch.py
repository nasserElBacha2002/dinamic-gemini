import json
import logging
from datetime import datetime, timezone
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pyodbc
import pytest

from src.database import sqlserver
from src.domain.assets.entities import SourceAsset, SourceAssetType
from src.infrastructure.database import sql_transaction
from src.infrastructure.database.sql_batch import cursor_executemany
from src.infrastructure.repositories.sql_source_asset_repository import SqlSourceAssetRepository
from src.observability.context import bind_request_ids, reset_request_ids
from src.observability.package_confirm import (
    CONFIRM_LOGGERS,
    configure_package_confirm_logging,
    log_confirm_stage,
)


def test_confirm_logging_is_scoped_and_correlated(caplog):
    loggers = [logging.getLogger(name) for name in CONFIRM_LOGGERS]
    levels = [logger.level for logger in loggers]
    root = logging.getLogger()
    root_level = root.level
    tokens = bind_request_ids(request_id="request", correlation_id="correlation")
    try:
        configure_package_confirm_logging()
        for logger in loggers:
            log_confirm_stage(logger, "PLAN", perf_counter(), package_id="pkg", import_id="csv")
    finally:
        reset_request_ids(tokens)
        for logger, level in zip(loggers, levels, strict=True):
            logger.setLevel(level)

    assert root.level == root_level
    records = [record for record in caplog.records if record.name in CONFIRM_LOGGERS]
    assert [record.name for record in records] == list(CONFIRM_LOGGERS)
    for record in records:
        data = json.loads(record.message)
        assert record.levelno == logging.INFO
        assert (data["package_id"], data["import_id"], data["correlation_id"]) == (
            "pkg", "csv", "correlation"
        )


def test_only_planned_rollback_uses_debug(monkeypatch, caplog):
    driver = Mock()
    monkeypatch.setattr(sql_transaction, "_pyodbc", driver)
    caplog.set_level(logging.DEBUG, logger=sql_transaction.__name__)
    with sql_transaction.SqlServerTransaction("fake") as txn:
        txn.rollback(expected=True)
    with sql_transaction.SqlServerTransaction("fake"):
        pass
    driver.connect.return_value.rollback.side_effect = RuntimeError("failure")
    with pytest.raises(RuntimeError), sql_transaction.SqlServerTransaction("fake") as txn:
        txn.rollback(expected=True)
    assert [record.levelno for record in caplog.records] == [
        logging.DEBUG, logging.WARNING, logging.ERROR
    ]


def test_atomic_cursor_scope_commits_once_and_rolls_back_on_failure(monkeypatch):
    conn = Mock()
    monkeypatch.setattr(sqlserver.pyodbc, "connect", Mock(return_value=conn))
    client = sqlserver.SqlServerClient("fake")
    with client.reuse_cursor_connection():
        with client.atomic_cursor_batch():
            with client.cursor() as cur:
                cur.execute("first")
            with client.cursor() as cur:
                cur.execute("second")
            conn.commit.assert_not_called()
        with pytest.raises(RuntimeError), client.atomic_cursor_batch():
            with client.cursor() as cur:
                cur.execute("rolled back")
            raise RuntimeError("injected")
    conn.commit.assert_called_once_with()
    conn.rollback.assert_called_once_with()
    conn.close.assert_called_once_with()
    assert conn.cursor.return_value.close.call_count == 3


def _asset(index):
    return SourceAsset(
        id=f"asset-{index}", aisle_id="aisle", type=SourceAssetType.PHOTO,
        original_filename="file.jpg", storage_path="file.jpg", mime_type="image/jpeg",
        uploaded_at=datetime.now(timezone.utc), upload_batch_id="batch",
        upload_client_file_id=f"file-{index}",
    )


def test_package_assets_reuse_existing_and_batch_only_missing():
    client = MagicMock()
    cur = client.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = [SimpleNamespace(candidate_id="asset-1", stored_id="winner")]
    cur.fast_executemany = False
    cur.executemany.side_effect = lambda *_: cur.fast_executemany or pytest.fail("missing fast flag")
    assert SqlSourceAssetRepository(client).try_save_package_assets(
        [_asset(1), _asset(2), _asset(3)]
    ) == {"asset-1": "winner", "asset-2": "asset-2", "asset-3": "asset-3"}
    client.cursor.assert_called_once_with()
    cur.executemany.assert_called_once()
    assert [values[0] for values in cur.executemany.call_args.args[1]] == ["asset-2", "asset-3"]
    assert cur.fast_executemany is False


def test_package_assets_reconcile_only_named_unique_index():
    client = MagicMock()
    cur = client.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = []
    cur.executemany.side_effect = pyodbc.IntegrityError("23000", "PK_source_assets")
    repo = SqlSourceAssetRepository(client)
    with pytest.raises(pyodbc.IntegrityError):
        repo.try_save_package_assets([_asset(1)])
    cur.executemany.side_effect = pyodbc.IntegrityError(
        "23000", "UQ_source_assets_aisle_upload_batch_client"
    )
    assert repo.try_save_package_assets([_asset(1)]) is None


def test_fast_batch_preserves_null_datetime_json_and_restores_shared_cursor_flag():
    cursor = Mock()
    cursor.fast_executemany = False
    now = datetime.now(timezone.utc)
    params = [(None, now, "{}"), ("present", now, '{"label": 1}')]

    def fail(sql, values):
        assert cursor.fast_executemany
        assert values == params
        raise RuntimeError("injected")

    cursor.executemany.side_effect = fail
    with pytest.raises(RuntimeError, match="injected"):
        cursor_executemany(
            cursor, "UPDATE", params, operation="batch-test", use_fast_executemany=True
        )
    assert cursor.fast_executemany is False


def test_counted_claim_batch_uses_first_row_for_duplicate_key():
    from src.application.ports.inventory_counted_product_label_repository import (
        InventoryCountedProductLabel,
    )
    from src.infrastructure.repositories.sql_inventory_counted_product_label_repository import (
        SqlInventoryCountedProductLabelRepository,
    )

    client = MagicMock()
    cursor = client.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [("first",), ("other",)]
    now = datetime.now(timezone.utc)
    rows = [
        InventoryCountedProductLabel(id_, "inv", "aisle", label, id_, "asset", "", id_, now)
        for id_, label in (("first", "AA"), ("duplicate", "aa"), ("other", "ZZ"))
    ]
    assert SqlInventoryCountedProductLabelRepository(client).try_claim_many(rows) == {
        "first", "other"
    }
    sql, params = cursor.execute.call_args.args
    assert "UPDLOCK, HOLDLOCK" in sql
    assert (params[0], params[9]) == ("first", "other")


def test_issued_label_batch_returns_normalized_ids_and_chunks_queries():
    from src.infrastructure.repositories.sql_issued_product_label_repository import (
        SqlIssuedProductLabelRepository,
    )

    client = MagicMock()
    cursor = client.cursor.return_value.__enter__.return_value
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(
        id="registry", client_id="client", label_id="L1", internal_code="sku",
        quantity=2, format_version="D1", checksum="x", payload="p",
        created_at=now, created_by=None,
    )
    cursor.fetchall.side_effect = [[row], []]
    results = SqlIssuedProductLabelRepository(client).get_by_label_ids(
        [f"L{index}" for index in range(401)]
    )
    assert results["L1"].quantity == 2
    assert [len(call.args[1]) for call in cursor.execute.call_args_list] == [400, 1]


def test_sql_batch_checks_owner_and_fence_before_inventory_lock():
    from src.domain.local_csv_import.errors import LOCAL_CSV_LEASE_LOST, LocalCsvImportError
    from src.infrastructure.repositories.sql_local_inventory_package_repository import (
        SqlLocalInventoryPackageRepository,
    )

    client = MagicMock()
    cursor = client.cursor.return_value.__enter__.return_value
    package = SimpleNamespace(inventory_id="inv", csv_import_id="csv")
    lease = SimpleNamespace(status="MATERIALIZING", materialization_owner="owner", fencing_version=7)
    cursor.fetchone.side_effect = [package, lease]
    repo = SqlLocalInventoryPackageRepository(client, csv_import_repo=Mock())
    with pytest.raises(LocalCsvImportError) as exc:
        repo.check_materialization_batch(
            package_id="pkg", owner="owner", fencing_version=6, repairing=False
        )
    assert exc.value.code == LOCAL_CSV_LEASE_LOST
    assert cursor.execute.call_count == 2

    cursor.execute.reset_mock()
    cursor.fetchone.side_effect = [
        package, lease, SimpleNamespace(id="inv", status="draft", deleted_at=None)
    ]
    repo.check_materialization_batch(
        package_id="pkg", owner="owner", fencing_version=7, repairing=False
    )
    assert cursor.execute.call_count == 3
    assert all("UPDLOCK" in call.args[0] for call in cursor.execute.call_args_list)


def test_atomic_batch_preserves_original_error_when_rollback_fails(monkeypatch, caplog):
    conn = Mock()
    original = pyodbc.InterfaceError("08S01", "connection lost")
    conn.rollback.side_effect = pyodbc.InterfaceError("08S01", "rollback connection lost")
    monkeypatch.setattr(sqlserver.pyodbc, "connect", Mock(return_value=conn))
    client = sqlserver.SqlServerClient("fake")

    with pytest.raises(pyodbc.InterfaceError) as failure, client.atomic_cursor_batch():
        assert client.atomic_connection is conn
        raise original

    assert failure.value is original
    assert client.atomic_connection is None
    conn.rollback.assert_called_once_with()
    conn.commit.assert_not_called()
    assert "SQL atomic batch rollback failed" in caplog.text


def test_counted_claim_batch_chunks_and_accumulates_winners():
    from src.application.ports.inventory_counted_product_label_repository import (
        InventoryCountedProductLabel,
    )
    from src.infrastructure.repositories.sql_inventory_counted_product_label_repository import (
        SqlInventoryCountedProductLabelRepository,
    )

    client = MagicMock()
    cursor = client.cursor.return_value.__enter__.return_value
    now = datetime.now(timezone.utc)
    ids = [f"{index:04d}" for index in range(250)]
    rows = [
        InventoryCountedProductLabel(id_, "inv", "aisle", id_, id_, "asset", "", id_, now)
        for id_ in ids
    ]
    cursor.fetchall.side_effect = [
        [(id_,) for id_ in ids[:200]],
        [(id_,) for id_ in ids[200:]],
    ]

    assert SqlInventoryCountedProductLabelRepository(client).try_claim_many(rows) == set(ids)
    assert [len(call.args[1]) for call in cursor.execute.call_args_list] == [1800, 450]
    assert cursor.fetchall.call_count == 2
    client.cursor.assert_called_once_with()


def test_confirm_logging_does_not_duplicate_when_root_handler_is_added_later(monkeypatch, capsys):
    root = logging.getLogger()
    logger = logging.Logger("package_confirm_test")
    logger.parent = root
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr("src.observability.package_confirm.CONFIRM_LOGGERS", (logger.name,))
    monkeypatch.setattr(logging, "getLogger", lambda name=None: logger if name else root)

    configure_package_confirm_logging()
    root_handler = logging.StreamHandler()
    root.addHandler(root_handler)
    try:
        logger.info("confirmation log marker")
    finally:
        root.removeHandler(root_handler)
        root_handler.close()
        for handler in logger.handlers[:]:
            logger.removeHandler(handler)
            handler.close()

    assert capsys.readouterr().err.count("confirmation log marker") == 1
