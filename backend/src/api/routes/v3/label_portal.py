"""Label portal operator API (isolated from Conteo clients)."""

from __future__ import annotations

from typing import cast

from fastapi import APIRouter, Depends, Header

from src.api.constants.route_paths import API_V3_LABEL_PORTAL_ROUTER_PREFIX
from src.api.dependencies import get_client_repo, get_clock
from src.api.errors import reraise_if_mapped
from src.api.schemas.label_portal_schemas import LabelPortalContextResponse
from src.api.schemas.product_label_schemas import (
    IssuedProductLabelResponse,
    IssueProductLabelsRequest,
    IssueProductLabelsResponse,
)
from src.application.dto.access_principal import AccessPrincipal
from src.application.ports.clock import Clock
from src.application.ports.label_portal_repositories import LabelPortalAccountRepository
from src.application.services.access_principal_factory import access_principal_from_auth_user
from src.application.services.image_processing.processing_action_idempotency_service import (
    ProcessingActionIdempotencyService,
)
from src.application.services.observability_access import CAP_PRODUCT_LABELS_ISSUE
from src.application.use_cases.product_labels import (
    IssueProductLabelsCommand,
    IssueProductLabelsUseCase,
)
from src.auth.dependencies import get_current_admin, require_observability_capability
from src.auth.label_portal_identity import is_label_portal_db_user_id
from src.auth.schemas import AuthUser
from src.runtime.app_container import get_app_container

router = APIRouter(
    prefix=API_V3_LABEL_PORTAL_ROUTER_PREFIX,
    tags=["label-portal"],
    dependencies=[Depends(get_current_admin)],
)


def _get_issued_repo():
    return get_app_container().get_issued_product_label_repo()


def _get_portal_account_repo() -> LabelPortalAccountRepository:
    return cast(LabelPortalAccountRepository, get_app_container().get_label_portal_account_repo())


def get_portal_issue_use_case(
    client_repo=Depends(get_client_repo),
    clock: Clock = Depends(get_clock),
) -> IssueProductLabelsUseCase:
    container = get_app_container()
    idempotency = ProcessingActionIdempotencyService(
        container.get_processing_action_idempotency_repo()
    )
    return IssueProductLabelsUseCase(
        client_repo=client_repo,
        issued_repo=_get_issued_repo(),
        clock=clock,
        idempotency=idempotency,
        label_portal_account_repo=container.get_label_portal_account_repo(),
    )


@router.get("/context", response_model=LabelPortalContextResponse)
def get_label_portal_context(
    user: AuthUser = Depends(require_observability_capability(CAP_PRODUCT_LABELS_ISSUE)),
    account_repo: LabelPortalAccountRepository = Depends(_get_portal_account_repo),
) -> LabelPortalContextResponse:
    account_id = (user.client_id or "").strip()
    if not account_id:
        from fastapi import status

        from src.auth.errors import AuthHttpError
        from src.auth.schemas import AuthError

        raise AuthHttpError(
            status_code=status.HTTP_403_FORBIDDEN,
            error=AuthError(code="FORBIDDEN", message="Missing portal account scope."),
        )
    account = account_repo.get_by_id(account_id)
    name = (user.account_name or "").strip() or (account.name if account else account_id)
    return LabelPortalContextResponse(account_id=account_id, account_name=name)


@router.post("/product-labels", response_model=IssueProductLabelsResponse, status_code=201)
def issue_portal_product_labels(
    body: IssueProductLabelsRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    use_case: IssueProductLabelsUseCase = Depends(get_portal_issue_use_case),
    user: AuthUser = Depends(require_observability_capability(CAP_PRODUCT_LABELS_ISSUE)),
    account_repo: LabelPortalAccountRepository = Depends(_get_portal_account_repo),
) -> IssueProductLabelsResponse:
    if not is_label_portal_db_user_id(user.id):
        from fastapi import status

        from src.auth.errors import AuthHttpError
        from src.auth.schemas import AuthError

        raise AuthHttpError(
            status_code=status.HTTP_403_FORBIDDEN,
            error=AuthError(code="FORBIDDEN", message="Label portal account required."),
        )
    account_id = (user.client_id or "").strip()
    if not account_id:
        from fastapi import status

        from src.auth.errors import AuthHttpError
        from src.auth.schemas import AuthError

        raise AuthHttpError(
            status_code=status.HTTP_403_FORBIDDEN,
            error=AuthError(code="FORBIDDEN", message="Missing portal account scope."),
        )
    if account_repo.get_by_id(account_id) is None:
        from fastapi import HTTPException

        raise HTTPException(status_code=404, detail="Portal account not found")
    principal: AccessPrincipal = access_principal_from_auth_user(user)
    try:
        result = use_case.execute(
            IssueProductLabelsCommand(
                client_id=account_id,
                internal_code=body.internal_code,
                quantity=body.quantity,
                count=body.count,
                created_by=user.id,
                principal=principal,
                idempotency_key=(idempotency_key or "").strip() or None,
            )
        )
    except Exception as exc:
        reraise_if_mapped(exc)
        raise
    return IssueProductLabelsResponse(
        items=[
            IssuedProductLabelResponse(
                label_id=item.label_id,
                internal_code=item.internal_code,
                quantity=item.quantity,
                format_version=item.format_version,
                checksum=item.checksum,
                payload=item.payload,
                created_at=item.created_at,
            )
            for item in result.items
        ]
    )
