/*
  Rollback 0119 — re-add inventory FK only when every target exists (best-effort).
*/

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_expires_at') IS NOT NULL
    ALTER TABLE dbo.remote_package_transfer_requests DROP COLUMN claim_expires_at;
GO

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_fencing_token') IS NOT NULL
BEGIN
    IF EXISTS (
        SELECT 1 FROM sys.default_constraints
        WHERE parent_object_id = OBJECT_ID(N'dbo.remote_package_transfer_requests')
          AND name = N'DF_remote_package_transfer_claim_fencing_token'
    )
        ALTER TABLE dbo.remote_package_transfer_requests
            DROP CONSTRAINT DF_remote_package_transfer_claim_fencing_token;
    ALTER TABLE dbo.remote_package_transfer_requests DROP COLUMN claim_fencing_token;
END;
GO

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'claim_owner_id') IS NOT NULL
    ALTER TABLE dbo.remote_package_transfer_requests DROP COLUMN claim_owner_id;
GO