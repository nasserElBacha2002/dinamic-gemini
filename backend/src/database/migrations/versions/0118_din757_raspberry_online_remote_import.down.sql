/*
  Rollback 0118_din757_raspberry_online_remote_import.
*/

IF OBJECT_ID(N'dbo.remote_package_transfer_requests', N'U') IS NOT NULL
    DROP TABLE dbo.remote_package_transfer_requests;
GO

IF OBJECT_ID(N'dbo.raspberry_scanner_devices', N'U') IS NOT NULL
    DROP TABLE dbo.raspberry_scanner_devices;
GO