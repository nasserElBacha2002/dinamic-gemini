"""Client-scoped physical product label mint API (D1 format).

Idempotency: optional ``Idempotency-Key`` replays the same mint batch (same payload) without
creating duplicate label_ids. Requests without a key mint new unique stickers (legacy behavior).
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header

from src.api.dependencies import get_client_repo, get_clock, require_client_scope
from src.api.errors import reraise_if_mapped
from src.api.schemas.product_label_schemas import (
    IssuedProductLabelResponse,
    IssueProductLabelsRequest,
    IssueProductLabelsResponse,
)
from src.application.dto.access_principal import AccessPrincipal
from src.application.ports.clock import Clock
from src.application.ports.repositories import ClientRepository
from src.application.services.image_processing.processing_action_idempotency_service import (
    ProcessingActionIdempotencyService,
)
from src.application.use_cases.product_labels import (
    IssueProductLabelsCommand,
    IssueProductLabelsUseCase,
)
from src.application.services.observability_access import CAP_PRODUCT_LABELS_ISSUE
from src.auth.dependencies import get_current_admin, require_observability_capability
from src.auth.schemas import AuthUser
from src.runtime.app_container import get_app_container

router = APIRouter(tags=["client-product-labels"])


def _get_issued_repo():
    return get_app_container().get_issued_product_label_repo()


def get_issue_product_labels_use_case(
    client_repo: ClientRepository = Depends(get_client_repo),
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
    )


@router.post(
    "/{client_id}/product-labels",
    response_model=IssueProductLabelsResponse,
    status_code=201,
)
def issue_product_labels(
    client_id: str,
    body: IssueProductLabelsRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    use_case: IssueProductLabelsUseCase = Depends(get_issue_product_labels_use_case),
    user: AuthUser = Depends(require_observability_capability(CAP_PRODUCT_LABELS_ISSUE)),
    principal: AccessPrincipal = Depends(require_client_scope),
) -> IssueProductLabelsResponse:
    try:
        result = use_case.execute(
            IssueProductLabelsCommand(
                client_id=client_id,
                internal_code=body.internal_code,
                quantity=body.quantity,
                count=body.count,
                created_by=user.id,
                principal=principal,
                idempotency_key=(idempotency_key or "").strip() or None,
            )
        )
    except Exception as exc:
        # ProductLabelIssueValidationError → mapped 422; other unexpected errors propagate.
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
