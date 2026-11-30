"""Platform admin — label portal accounts and users."""

from __future__ import annotations

from fastapi import APIRouter, Depends, status

from src.api.constants.route_paths import API_V3_ADMIN_ROUTER_PREFIX
from src.api.dependencies import get_clock
from src.api.errors import reraise_if_mapped
from src.api.schemas.label_portal_schemas import (
    CreateLabelPortalAccountRequest,
    CreateLabelPortalUserRequest,
    LabelPortalAccountResponse,
    LabelPortalDirectoryResponse,
    LabelPortalUserResponse,
    UpdateLabelPortalUserRequest,
)
from src.application.ports.clock import Clock
from src.application.services.observability_access import CAP_LABEL_PORTAL_MANAGE
from src.application.use_cases.label_portal.manage_users import (
    CreateLabelPortalAccountCommand,
    CreateLabelPortalUserCommand,
    ManageLabelPortalUseCase,
    UpdateLabelPortalUserCommand,
)
from src.auth.dependencies import get_current_admin, require_observability_capability
from src.auth.schemas import AuthUser
from src.runtime.app_container import get_app_container

router = APIRouter(
    prefix=API_V3_ADMIN_ROUTER_PREFIX,
    tags=["admin-label-portal"],
    dependencies=[Depends(require_observability_capability(CAP_LABEL_PORTAL_MANAGE))],
)


def _use_case(clock: Clock = Depends(get_clock)) -> ManageLabelPortalUseCase:
    container = get_app_container()
    return ManageLabelPortalUseCase(
        account_repo=container.get_label_portal_account_repo(),
        user_repo=container.get_label_portal_user_repo(),
        clock=clock,
    )


def _account_row(a) -> LabelPortalAccountResponse:
    return LabelPortalAccountResponse(
        id=a.id,
        name=a.name,
        is_active=a.is_active,
        created_at=a.created_at,
        updated_at=a.updated_at,
    )


def _user_row(u) -> LabelPortalUserResponse:
    return LabelPortalUserResponse(
        id=u.id,
        account_id=u.account_id,
        username=u.username,
        full_name=u.full_name,
        is_active=u.is_active,
        auth_version=u.auth_version,
        last_login_at=u.last_login_at,
        created_at=u.created_at,
        updated_at=u.updated_at,
    )


@router.get("/label-portal/directory", response_model=LabelPortalDirectoryResponse)
def list_label_portal_directory(
    use_case: ManageLabelPortalUseCase = Depends(_use_case),
) -> LabelPortalDirectoryResponse:
    accounts, users = use_case.list_directory()
    return LabelPortalDirectoryResponse(
        accounts=[_account_row(a) for a in accounts],
        users=[_user_row(u) for u in users],
    )


@router.post(
    "/label-portal/accounts",
    response_model=LabelPortalAccountResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_label_portal_account(
    body: CreateLabelPortalAccountRequest,
    use_case: ManageLabelPortalUseCase = Depends(_use_case),
) -> LabelPortalAccountResponse:
    try:
        account = use_case.create_account(CreateLabelPortalAccountCommand(name=body.name))
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return _account_row(account)


@router.post(
    "/label-portal/users",
    response_model=LabelPortalUserResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_label_portal_user(
    body: CreateLabelPortalUserRequest,
    use_case: ManageLabelPortalUseCase = Depends(_use_case),
    admin: AuthUser = Depends(get_current_admin),
) -> LabelPortalUserResponse:
    try:
        user = use_case.create_user(
            CreateLabelPortalUserCommand(
                account_id=body.account_id,
                username=body.username,
                password=body.password,
                full_name=body.full_name,
                created_by=admin.id,
            )
        )
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return _user_row(user)


@router.patch("/label-portal/users/{user_id}", response_model=LabelPortalUserResponse)
def update_label_portal_user(
    user_id: str,
    body: UpdateLabelPortalUserRequest,
    use_case: ManageLabelPortalUseCase = Depends(_use_case),
) -> LabelPortalUserResponse:
    try:
        user = use_case.update_user(
            UpdateLabelPortalUserCommand(
                user_id=user_id,
                full_name=body.full_name,
                is_active=body.is_active,
                new_password=body.new_password,
            )
        )
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return _user_row(user)
