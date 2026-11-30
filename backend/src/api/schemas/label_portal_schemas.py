"""API schemas — label portal admin and mint."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class LabelPortalAccountResponse(BaseModel):
    id: str
    name: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class LabelPortalUserResponse(BaseModel):
    id: str
    account_id: str
    username: str
    full_name: str | None
    is_active: bool
    auth_version: int
    last_login_at: datetime | None
    created_at: datetime
    updated_at: datetime


class LabelPortalDirectoryResponse(BaseModel):
    accounts: list[LabelPortalAccountResponse]
    users: list[LabelPortalUserResponse]


class CreateLabelPortalAccountRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=200)


class CreateLabelPortalUserRequest(BaseModel):
    account_id: str = Field(..., min_length=1)
    username: str = Field(..., min_length=3, max_length=128)
    password: str = Field(..., min_length=8, max_length=256)
    full_name: str | None = Field(default=None, max_length=200)


class UpdateLabelPortalUserRequest(BaseModel):
    full_name: str | None = Field(default=None, max_length=200)
    is_active: bool = True
    new_password: str | None = Field(default=None, min_length=8, max_length=256)


class LabelPortalContextResponse(BaseModel):
    account_id: str
    account_name: str
