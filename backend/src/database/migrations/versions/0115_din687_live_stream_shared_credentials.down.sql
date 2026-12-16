/*
  DIN-687 rollback — restore username UNIQUE constraints (fails if duplicate usernames exist).
*/

IF OBJECT_ID(N'dbo.aisle_live_channel_credentials', N'U') IS NOT NULL
BEGIN
    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE name = N'IX_aisle_live_channel_publish_username'
          AND object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        DROP INDEX IX_aisle_live_channel_publish_username ON dbo.aisle_live_channel_credentials;

    IF EXISTS (
        SELECT 1 FROM sys.indexes
        WHERE name = N'IX_aisle_live_channel_read_username'
          AND object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        DROP INDEX IX_aisle_live_channel_read_username ON dbo.aisle_live_channel_credentials;

    IF NOT EXISTS (
        SELECT 1
        FROM sys.key_constraints
        WHERE name = N'UQ_aisle_live_channel_pub_user'
          AND parent_object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        ALTER TABLE dbo.aisle_live_channel_credentials
            ADD CONSTRAINT UQ_aisle_live_channel_pub_user UNIQUE (publish_username);

    IF NOT EXISTS (
        SELECT 1
        FROM sys.key_constraints
        WHERE name = N'UQ_aisle_live_channel_read_user'
          AND parent_object_id = OBJECT_ID(N'dbo.aisle_live_channel_credentials')
    )
        ALTER TABLE dbo.aisle_live_channel_credentials
            ADD CONSTRAINT UQ_aisle_live_channel_read_user UNIQUE (read_username);
END;
GO