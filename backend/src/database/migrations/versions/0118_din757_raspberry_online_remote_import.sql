/*
  DIN-757 — Raspberry online recognition, heartbeat, remote package import.

  Additive:
  - raspberry_scanner_devices (per-client device identity + revocable token hashes)
  - remote_package_transfer_requests (web-initiated pull via device poll)

  Rollback: 0118_din757_raspberry_online_remote_import.down.sql
*/

/* Partial apply repair: DEV deploy failed when client_id was NVARCHAR (clients.id is VARCHAR(36)). */
IF OBJECT_ID(N'dbo.raspberry_scanner_devices', N'U') IS NOT NULL
AND NOT EXISTS (
    SELECT 1 FROM sys.foreign_keys
    WHERE parent_object_id = OBJECT_ID(N'dbo.raspberry_scanner_devices')
      AND name = N'FK_raspberry_scanner_devices_client'
)
BEGIN
    ALTER TABLE dbo.raspberry_scanner_devices ALTER COLUMN client_id VARCHAR(36) NOT NULL;
    ALTER TABLE dbo.raspberry_scanner_devices WITH CHECK ADD CONSTRAINT FK_raspberry_scanner_devices_client
        FOREIGN KEY (client_id) REFERENCES dbo.clients(id);
END;
GO

IF OBJECT_ID(N'dbo.raspberry_scanner_devices', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.raspberry_scanner_devices (
        device_id NVARCHAR(128) NOT NULL,
        client_id VARCHAR(36) NOT NULL,
        display_name NVARCHAR(256) NOT NULL,
        token_hash NVARCHAR(128) NOT NULL,
        revoked_at DATETIME2 NULL,
        last_heartbeat_at DATETIME2 NULL,
        software_version NVARCHAR(64) NULL,
        metadata_json NVARCHAR(MAX) NULL,
        created_at DATETIME2 NOT NULL
            CONSTRAINT DF_raspberry_scanner_devices_created_at DEFAULT SYSUTCDATETIME(),
        updated_at DATETIME2 NOT NULL
            CONSTRAINT DF_raspberry_scanner_devices_updated_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_raspberry_scanner_devices PRIMARY KEY (device_id),
        CONSTRAINT FK_raspberry_scanner_devices_client
            FOREIGN KEY (client_id) REFERENCES dbo.clients(id),
        CONSTRAINT UQ_raspberry_scanner_devices_token_hash UNIQUE (token_hash)
    );
END;
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'IX_raspberry_scanner_devices_client'
      AND object_id = OBJECT_ID(N'dbo.raspberry_scanner_devices')
)
BEGIN
    CREATE INDEX IX_raspberry_scanner_devices_client
        ON dbo.raspberry_scanner_devices (client_id, revoked_at, last_heartbeat_at DESC);
END;
GO

IF OBJECT_ID(N'dbo.remote_package_transfer_requests', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.remote_package_transfer_requests (
        id NVARCHAR(64) NOT NULL,
        client_id VARCHAR(36) NOT NULL,
        device_id NVARCHAR(128) NOT NULL,
        target_inventory_id VARCHAR(36) NOT NULL,
        source_inventory_id VARCHAR(36) NULL,
        source_capture_session_id NVARCHAR(128) NOT NULL,
        source_export_id NVARCHAR(128) NOT NULL,
        idempotency_key NVARCHAR(128) NOT NULL,
        status NVARCHAR(32) NOT NULL,
        package_id NVARCHAR(64) NULL,
        server_export_id NVARCHAR(128) NULL,
        error_code NVARCHAR(64) NULL,
        error_message NVARCHAR(512) NULL,
        created_by_user_id NVARCHAR(64) NULL,
        expires_at DATETIME2 NOT NULL,
        created_at DATETIME2 NOT NULL
            CONSTRAINT DF_remote_package_transfer_requests_created_at DEFAULT SYSUTCDATETIME(),
        updated_at DATETIME2 NOT NULL
            CONSTRAINT DF_remote_package_transfer_requests_updated_at DEFAULT SYSUTCDATETIME(),
        CONSTRAINT PK_remote_package_transfer_requests PRIMARY KEY (id),
        CONSTRAINT FK_remote_package_transfer_requests_client
            FOREIGN KEY (client_id) REFERENCES dbo.clients(id),
        CONSTRAINT FK_remote_package_transfer_requests_device
            FOREIGN KEY (device_id) REFERENCES dbo.raspberry_scanner_devices(device_id),
        CONSTRAINT FK_remote_package_transfer_requests_inventory
            FOREIGN KEY (target_inventory_id) REFERENCES dbo.inventories(id),
        CONSTRAINT UX_remote_package_transfer_requests_idempotency
            UNIQUE (client_id, idempotency_key),
        CONSTRAINT CK_remote_package_transfer_requests_status CHECK (
            status IN (
                N'pending',
                N'transferring',
                N'received',
                N'preview_ready',
                N'confirmed',
                N'failed'
            )
        )
    );
END;
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'IX_remote_package_transfer_requests_device_pending'
      AND object_id = OBJECT_ID(N'dbo.remote_package_transfer_requests')
)
BEGIN
    CREATE INDEX IX_remote_package_transfer_requests_device_pending
        ON dbo.remote_package_transfer_requests (device_id, status, expires_at);
END;
GO