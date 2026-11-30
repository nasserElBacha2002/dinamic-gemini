/*
  Label portal — persistent accounts and users (independent from Conteo clients).
  Relax issued_product_labels.client_id FK so portal scope ids can mint without dbo.clients row.
*/

IF OBJECT_ID(N'dbo.label_portal_accounts', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.label_portal_accounts (
        id VARCHAR(36) NOT NULL,
        name NVARCHAR(200) NOT NULL,
        is_active BIT NOT NULL CONSTRAINT DF_label_portal_accounts_active DEFAULT (1),
        created_at DATETIME2 NOT NULL,
        updated_at DATETIME2 NOT NULL,
        CONSTRAINT PK_label_portal_accounts PRIMARY KEY (id)
    );
END;
GO

IF OBJECT_ID(N'dbo.label_portal_users', N'U') IS NULL
BEGIN
    CREATE TABLE dbo.label_portal_users (
        id VARCHAR(36) NOT NULL,
        account_id VARCHAR(36) NOT NULL,
        username NVARCHAR(128) NOT NULL,
        full_name NVARCHAR(200) NULL,
        password_hash NVARCHAR(256) NOT NULL,
        is_active BIT NOT NULL CONSTRAINT DF_label_portal_users_active DEFAULT (1),
        auth_version INT NOT NULL CONSTRAINT DF_label_portal_users_auth_version DEFAULT (1),
        last_login_at DATETIME2 NULL,
        created_at DATETIME2 NOT NULL,
        updated_at DATETIME2 NOT NULL,
        created_by NVARCHAR(128) NULL,
        CONSTRAINT PK_label_portal_users PRIMARY KEY (id),
        CONSTRAINT FK_label_portal_users_account
            FOREIGN KEY (account_id) REFERENCES dbo.label_portal_accounts(id),
        CONSTRAINT UQ_label_portal_users_username UNIQUE (username)
    );
END;
GO

IF NOT EXISTS (
    SELECT 1 FROM sys.indexes
    WHERE name = N'IX_label_portal_users_account'
      AND object_id = OBJECT_ID(N'dbo.label_portal_users')
)
    CREATE NONCLUSTERED INDEX IX_label_portal_users_account
        ON dbo.label_portal_users(account_id, is_active);
GO

IF EXISTS (
    SELECT 1 FROM sys.foreign_keys
    WHERE name = N'FK_issued_product_labels_client'
      AND parent_object_id = OBJECT_ID(N'dbo.issued_product_labels')
)
BEGIN
    ALTER TABLE dbo.issued_product_labels DROP CONSTRAINT FK_issued_product_labels_client;
END;
GO