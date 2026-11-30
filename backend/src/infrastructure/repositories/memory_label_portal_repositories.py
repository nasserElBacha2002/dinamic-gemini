"""In-memory label portal repositories (dev/tests without SQL)."""

from __future__ import annotations

from collections.abc import Sequence

from src.application.ports.label_portal_repositories import (
    LabelPortalAccountRepository,
    LabelPortalUserRepository,
)
from src.domain.label_portal.entities import LabelPortalAccount, LabelPortalUser


class MemoryLabelPortalAccountRepository(LabelPortalAccountRepository):
    def __init__(self) -> None:
        self._accounts: dict[str, LabelPortalAccount] = {}

    def save(self, account: LabelPortalAccount) -> None:
        self._accounts[account.id] = account

    def get_by_id(self, account_id: str) -> LabelPortalAccount | None:
        return self._accounts.get((account_id or "").strip())

    def list_all(self) -> Sequence[LabelPortalAccount]:
        return sorted(self._accounts.values(), key=lambda a: a.name.lower())


class MemoryLabelPortalUserRepository(LabelPortalUserRepository):
    def __init__(self) -> None:
        self._users: dict[str, LabelPortalUser] = {}
        self._by_username: dict[str, str] = {}

    def save(self, user: LabelPortalUser) -> None:
        self._users[user.id] = user
        key = (user.username or "").strip().lower()
        if key:
            self._by_username[key] = user.id

    def get_by_id(self, user_id: str) -> LabelPortalUser | None:
        return self._users.get((user_id or "").strip())

    def get_by_username(self, username: str) -> LabelPortalUser | None:
        uid = self._by_username.get((username or "").strip().lower())
        if not uid:
            return None
        return self._users.get(uid)

    def list_all(self) -> Sequence[LabelPortalUser]:
        return sorted(self._users.values(), key=lambda u: u.username.lower())

    def list_by_account(self, account_id: str) -> Sequence[LabelPortalUser]:
        aid = (account_id or "").strip()
        return [u for u in self._users.values() if u.account_id == aid]
