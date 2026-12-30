/*
  DIN-735 — persist lossless RAW physical events from Raspberry ZIP packages.

  Additive:
  - local_inventory_packages.raw_event_count / raw_events_checksum_sha256
  - local_inventory_package_raw_events (auditable evidence, not productive results)

  Rollback: 0116_din735_package_raw_events.down.sql
  Impact: existing packages remain valid with raw_event_count=0 and no child rows.
*/

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_event_count') IS NULL
BEGIN
    ALTER TABLE dbo.local_inventory_packages
        ADD raw_event_count INT NOT NULL
            CONSTRAINT DF_local_inventory_packages_raw_event_count DEFAULT 0;
END;
GO

IF COL_LENGTH(N'dbo.local_inventory_packages', N'raw_events_checksum_sha256') IS NULL
BEGIN
    ALTER TABLE dbo.local_inventory_packages
        ADD raw_events_checksum_sha256 NVARCHAR(80) NULL;
END;
GO

IF OBJECT_ID(N'dbo.local_inventory_package_raw_events', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.local_inventory_package_raw_events (
        id VARCHAR(36) NOT NULL PRIMARY KEY,
        package_id VARCHAR(36) NOT NULL,
        inventory_id VARCHAR(36) NOT NULL,
        export_id NVARCHAR(255) NOT NULL,
        capture_session_id NVARCHAR(255) NOT NULL,
        event_id NVARCHAR(64) NOT NULL,
        sequence INT NOT NULL,
        scanner_sequence INT NULL,
        received_at_utc NVARCHAR(64) NULL,
        record_type NVARCHAR(32) NOT NULL,
        payload_bytes_b64 NVARCHAR(MAX) NOT NULL,
        payload_text NVARCHAR(MAX) NULL,
        payload_utf8_valid BIT NOT NULL,
        payload_sha256 NVARCHAR(80) NOT NULL,
        transport_kind NVARCHAR(32) NULL,
        transport_detail NVARCHAR(MAX) NULL,
        classification NVARCHAR(64) NULL,
        accepted BIT NULL,
        capture_photo_id NVARCHAR(255) NULL,
        photo_status NVARCHAR(32) NOT NULL,
        recognition_error NVARCHAR(MAX) NULL,
        original_json NVARCHAR(MAX) NOT NULL,
        CONSTRAINT FK_local_inventory_package_raw_events_package
            FOREIGN KEY (package_id) REFERENCES dbo.local_inventory_packages(id) ON DELETE CASCADE,
        CONSTRAINT FK_local_inventory_package_raw_events_inventory
            FOREIGN KEY (inventory_id) REFERENCES dbo.inventories(id),
        CONSTRAINT UX_local_inventory_package_raw_events_pkg_event
            UNIQUE (package_id, event_id),
        CONSTRAINT UX_local_inventory_package_raw_events_inv_export_event
            UNIQUE (inventory_id, export_id, event_id),
        CONSTRAINT CK_local_inventory_package_raw_events_type
            CHECK (record_type IN ('PHYSICAL', 'TRANSPORT')),
        CONSTRAINT CK_local_inventory_package_raw_events_photo_status
            CHECK (photo_status IN ('COMPLETE', 'FAILED', 'ABSENT', 'PENDING'))
    );
END;
GO

IF NOT EXISTS (
    SELECT 1
    FROM sys.indexes
    WHERE name = N'IX_local_inventory_package_raw_events_session'
      AND object_id = OBJECT_ID(N'dbo.local_inventory_package_raw_events')
)
BEGIN
    CREATE INDEX IX_local_inventory_package_raw_events_session
        ON dbo.local_inventory_package_raw_events (inventory_id, capture_session_id, sequence);
END;
GO
