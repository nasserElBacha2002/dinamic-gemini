"""SQL Server repositories for label portal identity."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from src.application.ports.label_portal_repositories import (
    LabelPortalAccountRepository,
    LabelPortalUserRepository,
)
from src.database.sqlserver import SqlServerClient
from src.domain.label_portal.entities import LabelPortalAccount, LabelPortalUser


def _parse_dt(value: object | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    return None


def _require_dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    raise TypeError(f"expected datetime, got {type(value)!r}")


class SqlLabelPortalAccountRepository(LabelPortalAccountRepository):
    def __init__(self, client: SqlServerClient) -> None:
        self._client = client

    def save(self, account: LabelPortalAccount) -> None:
        with self._client.cursor() as cur:
            cur.execute(
                """
                MERGE dbo.label_portal_accounts AS t
                USING (SELECT ? AS id) AS s ON t.id = s.id
                WHEN MATCHED THEN
                    UPDATE SET
                        name = ?,
                        is_active = ?,
                        updated_at = ?
                WHEN NOT MATCHED THEN
                    INSERT (id, name, is_active, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?);
                """,
                (
                    account.id,
                    account.name,
                    1 if account.is_active else 0,
                    account.updated_at,
                    account.id,
                    account.name,
                    1 if account.is_active else 0,
                    account.created_at,
                    account.updated_at,
                ),
            )

    def get_by_id(self, account_id: str) -> LabelPortalAccount | None:
        aid = (account_id or "").strip()
        if not aid:
            return None
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, is_active, created_at, updated_at
                FROM dbo.label_portal_accounts WHERE id = ?
                """,
                (aid,),
            )
            row = cur.fetchone()
        if not row:
            return None
        return LabelPortalAccount(
            id=str(row[0]),
            name=str(row[1]),
            is_active=bool(row[2]),
            created_at=row[3],
            updated_at=row[4],
        )

    def list_all(self) -> Sequence[LabelPortalAccount]:
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, name, is_active, created_at, updated_at
                FROM dbo.label_portal_accounts ORDER BY name
                """
            )
            rows = cur.fetchall()
        return [
            LabelPortalAccount(
                id=str(r[0]),
                name=str(r[1]),
                is_active=bool(r[2]),
                created_at=r[3],
                updated_at=r[4],
            )
            for r in rows
        ]


class SqlLabelPortalUserRepository(LabelPortalUserRepository):
    def __init__(self, client: SqlServerClient) -> None:
        self._client = client

    def save(self, user: LabelPortalUser) -> None:
        with self._client.cursor() as cur:
            cur.execute(
                """
                MERGE dbo.label_portal_users AS t
                USING (SELECT ? AS id) AS s ON t.id = s.id
                WHEN MATCHED THEN
                    UPDATE SET
                        account_id = ?,
                        username = ?,
                        full_name = ?,
                        password_hash = ?,
                        is_active = ?,
                        auth_version = ?,
                        last_login_at = ?,
                        updated_at = ?,
                        created_by = ?
                WHEN NOT MATCHED THEN
                    INSERT (
                        id, account_id, username, full_name, password_hash,
                        is_active, auth_version, last_login_at, created_at, updated_at, created_by
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    user.id,
                    user.account_id,
                    user.username,
                    user.full_name,
                    user.password_hash,
                    1 if user.is_active else 0,
                    user.auth_version,
                    user.last_login_at,
                    user.updated_at,
                    user.created_by,
                    user.id,
                    user.account_id,
                    user.username,
                    user.full_name,
                    user.password_hash,
                    1 if user.is_active else 0,
                    user.auth_version,
                    user.last_login_at,
                    user.created_at,
                    user.updated_at,
                    user.created_by,
                ),
            )

    def get_by_id(self, user_id: str) -> LabelPortalUser | None:
        uid = (user_id or "").strip()
        if not uid:
            return None
        return self._row_to_user(self._fetch_one("id = ?", (uid,)))

    def get_by_username(self, username: str) -> LabelPortalUser | None:
        uname = (username or "").strip()
        if not uname:
            return None
        return self._row_to_user(self._fetch_one("username = ?", (uname,)))

    def list_all(self) -> Sequence[LabelPortalUser]:
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, account_id, username, full_name, password_hash, is_active,
                       auth_version, last_login_at, created_at, updated_at, created_by
                FROM dbo.label_portal_users ORDER BY username
                """
            )
            rows = cur.fetchall()
        return _users_from_rows(self, rows)

    def list_by_account(self, account_id: str) -> Sequence[LabelPortalUser]:
        aid = (account_id or "").strip()
        if not aid:
            return []
        with self._client.cursor() as cur:
            cur.execute(
                """
                SELECT id, account_id, username, full_name, password_hash, is_active,
                       auth_version, last_login_at, created_at, updated_at, created_by
                FROM dbo.label_portal_users WHERE account_id = ? ORDER BY username
                """,
                (aid,),
            )
            rows = cur.fetchall()
        return _users_from_rows(self, rows)

    def _fetch_one(self, where_sql: str, params: tuple[object, ...]) -> tuple[object, ...] | None:
        with self._client.cursor() as cur:
            cur.execute(
                f"""
                SELECT id, account_id, username, full_name, password_hash, is_active,
                       auth_version, last_login_at, created_at, updated_at, created_by
                FROM dbo.label_portal_users WHERE {where_sql}
                """,
                params,
            )
            row = cur.fetchone()
            if row is None:
                return None
            return tuple(row)

    @staticmethod
    def _row_to_user(row: tuple[object, ...] | None) -> LabelPortalUser | None:
        if not row:
            return None
        return LabelPortalUser(
            id=str(row[0]),
            account_id=str(row[1]),
            username=str(row[2]),
            full_name=str(row[3]) if row[3] else None,
            password_hash=str(row[4]),
            is_active=bool(row[5]),
            auth_version=int(str(row[6])),
            last_login_at=_parse_dt(row[7]),
            created_at=_require_dt(row[8]),
            updated_at=_require_dt(row[9]),
            created_by=str(row[10]) if row[10] else None,
        )


def _users_from_rows(repo: SqlLabelPortalUserRepository, rows: list[tuple[object, ...]]) -> list[LabelPortalUser]:
    users: list[LabelPortalUser] = []
    for row in rows:
        user = repo._row_to_user(row)
        if user is not None:
            users.append(user)
    return users
