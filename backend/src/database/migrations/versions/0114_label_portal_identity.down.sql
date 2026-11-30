IF OBJECT_ID(N'dbo.label_portal_users', N'U') IS NOT NULL
    DROP TABLE dbo.label_portal_users;
GO

IF OBJECT_ID(N'dbo.label_portal_accounts', N'U') IS NOT NULL
    DROP TABLE dbo.label_portal_accounts;
GO

-- FK to clients is not restored automatically (portal rows may exist without matching clients).