/*
  DIN-757 corrections — persist expected package checksums on remote transfers.

  Rollback: 0119_din757_transfer_package_checksums.down.sql
*/

IF COL_LENGTH(N'dbo.remote_package_transfer_requests', N'expected_package_checksum_sha256') IS NULL
BEGIN
    ALTER TABLE dbo.remote_package_transfer_requests
        ADD expected_package_checksum_sha256 NVARCHAR(80) NULL,
            expected_csv_checksum_sha256 NVARCHAR(80) NULL;
END;
GO
