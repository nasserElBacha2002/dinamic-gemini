/*
  DIN-687 — shared fixed publish/read usernames may repeat across aisle channels.
  Drops per-username UNIQUE constraints; keeps lookup indexes non-unique.
*/

IF OBJECT_ID(N'dbo.aisle_live_channel_credentials', N'U') IS NOT NULL
BEGIN
    IF EXISTS (
        SELECT 1
        FROM sys.key_constraints
        WHERE name = N'UQ_aisle_live_channel_pub_user'
          AND parent_object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        ALTER TABLE dbo.aisle_live_channel_credentials
            DROP CONSTRAINT UQ_aisle_live_channel_pub_user;

    IF EXISTS (
        SELECT 1
        FROM sys.key_constraints
        WHERE name = N'UQ_aisle_live_channel_read_user'
          AND parent_object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        ALTER TABLE dbo.aisle_live_channel_credentials
            DROP CONSTRAINT UQ_aisle_live_channel_read_user;
END;
GO

IF OBJECT_ID(N'dbo.aisle_live_channel_credentials', N'U') IS NOT NULL
AND NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'IX_aisle_live_channel_publish_username'
      AND object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
)
BEGIN
    CREATE INDEX IX_aisle_live_channel_publish_username
        ON dbo.aisle_live_channel_credentials (publish_username);
END;
GO

IF OBJECT_ID(N'dbo.aisle_live_channel_credentials', N'U') IS NOT NULL
AND NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'IX_aisle_live_channel_read_username'
      AND object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
)
BEGIN
    CREATE INDEX IX_aisle_live_channel_read_username
        ON dbo.aisle_live_channel_credentials (read_username);
END;
GO