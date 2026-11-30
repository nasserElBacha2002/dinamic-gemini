"""Persistence ports for label portal accounts and users."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from src.domain.label_portal.entities import LabelPortalAccount, LabelPortalUser


class LabelPortalAccountRepository(Protocol):
    def save(self, account: LabelPortalAccount) -> None: ...

    def get_by_id(self, account_id: str) -> LabelPortalAccount | None: ...

    def list_all(self) -> Sequence[LabelPortalAccount]: ...


class LabelPortalUserRepository(Protocol):
    def save(self, user: LabelPortalUser) -> None: ...

    def get_by_id(self, user_id: str) -> LabelPortalUser | None: ...

    def get_by_username(self, username: str) -> LabelPortalUser | None: ...

    def list_all(self) -> Sequence[LabelPortalUser]: ...

    def list_by_account(self, account_id: str) -> Sequence[LabelPortalUser]: ...
