/*
  DIN-735 — durable lossless JSONL bytes on local inventory packages.

  Additive:
  - local_inventory_packages.raw_events_jsonl (original raw_events.jsonl UTF-8 text)

  Staging files are deleted after confirm. This column is the durable source
  for byte-for-byte recovery of PHYSICAL + ENRICHMENT records.

  Rollback: 0117_din735_package_raw_events_jsonl.down.sql
  Impact: existing packages remain valid with raw_events_jsonl NULL.
*/

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_events_jsonl') IS NULL
BEGIN
    ALTER TABLE dbo.local_inventory_packages
        ADD raw_events_jsonl NVARCHAR(MAX) NULL;
END;
GO
