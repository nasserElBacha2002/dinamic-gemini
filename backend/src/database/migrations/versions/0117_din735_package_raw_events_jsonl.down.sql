/*
  Rollback DIN-735 durable JSONL bytes.
  Safe: drops the additive column. Event rows and CSV/package records stay.
*/

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_events_jsonl') IS NOT NULL
BEGIN
    ALTER TABLE dbo.local_inventory_packages
        DROP COLUMN raw_events_jsonl;
END;
GO
