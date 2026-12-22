"""SQL Server claims for aisle-scoped product label_id uniqueness."""

from __future__ import annotations

from src.application.errors import ProductLabelAlreadyClaimedError
from src.application.ports.inventory_counted_product_label_repository import (
    InventoryCountedProductLabel,
    InventoryCountedProductLabelRepository,
)
from src.database.sqlserver import SqlServerClient
from src.infrastructure.database.sql_batch import chunked
from src.infrastructure.database.sql_transaction import sql_repository_cursor
from src.infrastructure.database.sql_unique_violation import is_sql_unique_violation


class SqlInventoryCountedProductLabelRepository(InventoryCountedProductLabelRepository):
    def __init__(self, client: SqlServerClient, *, connection: object | None = None) -> None:
        self._client = client
        self._connection = connection

    def try_claim(self, row: InventoryCountedProductLabel) -> bool:
        try:
            with sql_repository_cursor(self._client, connection=self._connection) as cur:
                cur.execute(
                    """
                    INSERT INTO inventory_counted_product_labels (
                        id, inventory_id, aisle_id, label_id, first_product_record_id,
                        first_source_asset_id, first_job_id, first_position_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row.id,
                        row.inventory_id,
                        row.aisle_id,
                        row.label_id.upper(),
                        row.first_product_record_id,
                        row.first_source_asset_id,
                        row.first_job_id,
                        row.first_position_id,
                        row.created_at,
                    ),
                )
            return True
        except Exception as exc:
            if is_sql_unique_violation(exc):
                return False
            raise

    def try_claim_many(self, rows: list[InventoryCountedProductLabel]) -> set[str]:
        if not rows:
            return set()
        first: dict[tuple[str, str], InventoryCountedProductLabel] = {}
        for row in rows:
            first.setdefault((row.aisle_id, row.label_id.upper()), row)
        ordered = [first[key] for key in sorted(first)]
        claimed: set[str] = set()
        with sql_repository_cursor(self._client, connection=self._connection) as cur:
            for batch in chunked(ordered, 200):
                params = tuple(
                    value for row in batch
                    for value in (
                        row.id, row.inventory_id, row.aisle_id, row.label_id.upper(),
                        row.first_product_record_id, row.first_source_asset_id, row.first_job_id,
                        row.first_position_id, row.created_at,
                    )
                )
                values = ", ".join(["(?, ?, ?, ?, ?, ?, ?, ?, ?)"] * len(batch))
                cur.execute(
                    "INSERT INTO inventory_counted_product_labels ("
                    "id, inventory_id, aisle_id, label_id, first_product_record_id, "
                    "first_source_asset_id, first_job_id, first_position_id, created_at) "
                    "OUTPUT inserted.id "
                    "SELECT incoming.* "
                    f"FROM (VALUES {values}) AS incoming("
                    "id, inventory_id, aisle_id, label_id, first_product_record_id, "
                    "first_source_asset_id, first_job_id, first_position_id, created_at) "
                    "WHERE NOT EXISTS (SELECT 1 FROM inventory_counted_product_labels AS existing "
                    "WITH (UPDLOCK, HOLDLOCK) WHERE existing.aisle_id = incoming.aisle_id "
                    "AND existing.label_id = incoming.label_id)",
                    params,
                )
                claimed.update(str(row[0]) for row in cur.fetchall())
        return claimed

    def claim_or_raise(self, row: InventoryCountedProductLabel) -> None:
        """Insert claim; raise ProductLabelAlreadyClaimedError on unique collision."""
        if not self.try_claim(row):
            raise ProductLabelAlreadyClaimedError(
                f"label_id already claimed in aisle: {row.label_id}"
            )

    def get(self, aisle_id: str, label_id: str) -> InventoryCountedProductLabel | None:
        with sql_repository_cursor(self._client, connection=self._connection) as cur:
            cur.execute(
                """
                SELECT id, inventory_id, aisle_id, label_id, first_product_record_id,
                       first_source_asset_id, first_job_id, first_position_id, created_at
                FROM inventory_counted_product_labels
                WHERE aisle_id = ? AND label_id = ?
                """,
                (aisle_id, label_id.upper()),
            )
            row = cur.fetchone()
        if not row:
            return None
        return InventoryCountedProductLabel(
            id=str(row.id),
            inventory_id=str(row.inventory_id),
            aisle_id=str(row.aisle_id),
            label_id=str(row.label_id),
            first_product_record_id=str(row.first_product_record_id),
            first_source_asset_id=str(row.first_source_asset_id),
            first_job_id=str(row.first_job_id),
            first_position_id=str(row.first_position_id),
            created_at=row.created_at,
        )
