"""Product label issue capability — DIN-563."""

from __future__ import annotations

from src.application.services.observability_access import (
    CAP_PRODUCT_LABELS_ISSUE,
    ROLE_LABEL_OPERATOR,
    capabilities_for_role,
    principal_has_capability,
)
from src.auth.schemas import AuthUser


def test_platform_and_company_admin_can_issue_product_labels() -> None:
    for role in ("platform_admin", "company_admin", "administrator", "admin"):
        assert CAP_PRODUCT_LABELS_ISSUE in capabilities_for_role(role)


def test_label_operator_has_only_issue_capability() -> None:
    caps = capabilities_for_role(ROLE_LABEL_OPERATOR)
    assert caps == frozenset({CAP_PRODUCT_LABELS_ISSUE})


def test_reader_cannot_issue_product_labels() -> None:
    user = AuthUser(id="r1", username="reader", role="reader")
    assert not principal_has_capability(user, CAP_PRODUCT_LABELS_ISSUE)
