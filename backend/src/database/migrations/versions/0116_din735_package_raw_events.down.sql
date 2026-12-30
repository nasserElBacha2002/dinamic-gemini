/*
  Rollback DIN-735 RAW event evidence.
  Safe: drops additive table and columns. Existing package/CSV rows are unchanged.
*/

IF OBJECT_ID(N'dbo.local_inventory_package_raw_events', N'U') IS NOT NULL
    DROP TABLE dbo.local_inventory_package_raw_events;
GO

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_events_checksum_sha256') IS NOT NULL
BEGIN
    ALTER TABLE dbo.local_inventory_packages
        DROP COLUMN raw_events_checksum_sha256;
END;
GO

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_event_count') IS NOT NULL
BEGIN
    IF EXISTS (
        SELECT 1
        FROM sys.default_constraints
        WHERE name = N'DF_local_inventory_packages_raw_event_count'
          AND parent_object_id = OBJECT_ID(N'dbo.local_inventory_packages')
    )
        ALTER TABLE dbo.local_inventory_packages
            DROP CONSTRAINT DF_local_inventory_packages_raw_event_count;
    ALTER TABLE dbo.local_inventory_packages DROP COLUMN raw_event_count;
END;
GO
