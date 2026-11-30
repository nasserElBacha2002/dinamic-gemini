"""Admin CRUD for label portal accounts and users."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4

from src.application.errors import ProductLabelIssueValidationError
from src.application.ports.clock import Clock
from src.application.ports.label_portal_repositories import (
    LabelPortalAccountRepository,
    LabelPortalUserRepository,
)
from src.auth.security import hash_password
from src.domain.label_portal.entities import LabelPortalAccount, LabelPortalUser

_MIN_USERNAME = 3
_MAX_USERNAME = 128


def _normalize_username(value: str) -> str:
    return (value or "").strip()


def _validate_username(value: str) -> str:
    uname = _normalize_username(value)
    if len(uname) < _MIN_USERNAME or len(uname) > _MAX_USERNAME:
        raise ProductLabelIssueValidationError("invalid username")
    if " " in uname:
        raise ProductLabelIssueValidationError("invalid username")
    return uname


@dataclass(frozen=True)
class CreateLabelPortalAccountCommand:
    name: str


@dataclass(frozen=True)
class CreateLabelPortalUserCommand:
    account_id: str
    username: str
    password: str
    full_name: str | None
    created_by: str | None


@dataclass(frozen=True)
class UpdateLabelPortalUserCommand:
    user_id: str
    full_name: str | None
    is_active: bool
    new_password: str | None


class ManageLabelPortalUseCase:
    def __init__(
        self,
        *,
        account_repo: LabelPortalAccountRepository,
        user_repo: LabelPortalUserRepository,
        clock: Clock,
    ) -> None:
        self._accounts = account_repo
        self._users = user_repo
        self._clock = clock

    def create_account(self, command: CreateLabelPortalAccountCommand) -> LabelPortalAccount:
        name = (command.name or "").strip()
        if not name or len(name) > 200:
            raise ProductLabelIssueValidationError("invalid account name")
        now = self._clock.now()
        account = LabelPortalAccount(
            id=str(uuid4()),
            name=name,
            is_active=True,
            created_at=now,
            updated_at=now,
        )
        self._accounts.save(account)
        return account

    def create_user(self, command: CreateLabelPortalUserCommand) -> LabelPortalUser:
        account_id = (command.account_id or "").strip()
        if self._accounts.get_by_id(account_id) is None:
            raise ProductLabelIssueValidationError("invalid account")
        username = _validate_username(command.username)
        if self._users.get_by_username(username):
            raise ProductLabelIssueValidationError("username taken")
        password = (command.password or "").strip()
        if len(password) < 8:
            raise ProductLabelIssueValidationError("invalid password")
        now = self._clock.now()
        user = LabelPortalUser(
            id=str(uuid4()),
            account_id=account_id,
            username=username,
            full_name=(command.full_name or "").strip() or None,
            password_hash=hash_password(password),
            is_active=True,
            auth_version=1,
            last_login_at=None,
            created_at=now,
            updated_at=now,
            created_by=(command.created_by or "").strip() or None,
        )
        self._users.save(user)
        return user

    def update_user(self, command: UpdateLabelPortalUserCommand) -> LabelPortalUser:
        uid = (command.user_id or "").strip()
        existing = self._users.get_by_id(uid)
        if existing is None:
            raise ProductLabelIssueValidationError("user not found")
        now = self._clock.now()
        auth_version = existing.auth_version
        password_hash = existing.password_hash
        new_password = (command.new_password or "").strip() if command.new_password else ""
        if new_password:
            if len(new_password) < 8:
                raise ProductLabelIssueValidationError("invalid password")
            password_hash = hash_password(new_password)
            auth_version += 1
        toggled_off = existing.is_active and not command.is_active
        if toggled_off:
            auth_version += 1
        user = LabelPortalUser(
            id=existing.id,
            account_id=existing.account_id,
            username=existing.username,
            full_name=(command.full_name or "").strip() or None,
            password_hash=password_hash,
            is_active=command.is_active,
            auth_version=auth_version,
            last_login_at=existing.last_login_at,
            created_at=existing.created_at,
            updated_at=now,
            created_by=existing.created_by,
        )
        self._users.save(user)
        return user

    def list_directory(
        self,
    ) -> tuple[list[LabelPortalAccount], list[LabelPortalUser]]:
        return list(self._accounts.list_all()), list(self._users.list_all())