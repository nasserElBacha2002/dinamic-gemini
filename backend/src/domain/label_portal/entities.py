"""Label portal identity — accounts and users (not Conteo clients)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass
class LabelPortalAccount:
    id: str
    name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


@dataclass
class LabelPortalUser:
    id: str
    account_id: str
    username: str
    full_name: str | None
    password_hash: str
    is_active: bool
    auth_version: int
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime
    created_by: str | None = None
