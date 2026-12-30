/*
  DIN-757 — remote transfer exclusive claim + fencing; provisional targets without inventory FK.

  Additive on top of 0118/0119. Safe to re-run.
  Rollback: 0120_din757_transfer_claim_fencing.down.sql
*/

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_owner_id') IS NULL
    ALTER TABLE dbo.remote_package_transfer_requests ADD claim_owner_id NVARCHAR(64) NULL;
GO

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_fencing_token') IS NULL
    ALTER TABLE dbo.remote_package_transfer_requests
        ADD claim_fencing_token BIGINT NOT NULL
            CONSTRAINT DF_remote_package_transfer_claim_fencing_token DEFAULT (0);
GO

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_expires_at') IS NULL
    ALTER TABLE dbo.remote_package_transfer_requests ADD claim_expires_at DATETIME2 NULL;
GO

IF EXISTS (
    SELECT 1 FROM sys.foreign_keys
    WHERE name = N'FK_remote_package_transfer_requests_inventory'
      AND parent_object_id = OBJECT_ID(N'dbo.remote_package_transfer_requests')
)
    ALTER TABLE dbo.remote_package_transfer_requests
        DROP CONSTRAINT FK_remote_package_transfer_requests_inventory;
GO