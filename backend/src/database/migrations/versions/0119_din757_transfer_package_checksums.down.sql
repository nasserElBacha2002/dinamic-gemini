/*
  Rollback 0119_din757_transfer_package_checksums.
*/

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'expected_package_checksum_sha256') IS NOT NULL
BEGIN
    ALTER TABLE dbo.remote_package_transfer_requests
        DROP COLUMN expected_package_checksum_sha256;
END;
GO

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'expected_csv_checksum_sha256') IS NOT NULL
BEGIN
    ALTER TABLE dbo.remote_package_transfer_requests
        DROP COLUMN expected_csv_checksum_sha256;
END;
GO
