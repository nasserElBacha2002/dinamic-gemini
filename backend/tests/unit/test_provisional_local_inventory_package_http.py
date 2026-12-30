"""HTTP E2E: provisional Pi ZIP → preview (scoped) → confirm with free aisle."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.api.dependencies import (
    get_confirm_local_inventory_package_use_case,
    get_preview_local_inventory_package_use_case,
)
from src.api.server import app
from src.auth.dependencies import get_current_admin
from src.auth.schemas import AuthUser
from src.runtime.v3_deps import get_client_repo, get_inventory_repo
from tests.unit.test_provisional_scanner_package_flow import (
    CLIENT_ID,
    INVENTORY_ID,
    _build_provisional_scanner_zip,
    _build_stack,
    _seed_client_and_supplier,
)

client = TestClient(app)


@pytest.fixture
def package_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, object]:
    stack = _build_stack(tmp_path)
    monkeypatch.setenv("SERVER_LOCAL_INVENTORY_PACKAGE_ENABLED", "true")
    from src.config import reload_settings

    reload_settings()
    inventory_repo = stack["inventory_repo"]
    client_repo, _ = _seed_client_and_supplier()
    app.dependency_overrides[get_current_admin] = lambda: AuthUser(
        id="admin", username="admin", role="administrator"
    )
    app.dependency_overrides[get_preview_local_inventory_package_use_case] = lambda: stack[
        "preview"
    ]
    app.dependency_overrides[get_confirm_local_inventory_package_use_case] = lambda: stack[
        "confirm"
    ]
    app.dependency_overrides[get_inventory_repo] = lambda: inventory_repo
    app.dependency_overrides[get_client_repo] = lambda: client_repo
    yield stack
    app.dependency_overrides.pop(get_current_admin, None)
    app.dependency_overrides.pop(get_preview_local_inventory_package_use_case, None)
    app.dependency_overrides.pop(get_confirm_local_inventory_package_use_case, None)
    app.dependency_overrides.pop(get_inventory_repo, None)
    app.dependency_overrides.pop(get_client_repo, None)


def test_provisional_preview_and_confirm_free_aisle_via_http(
    package_stack: dict[str, object],
) -> None:
    del package_stack
    zip_bytes = _build_provisional_scanner_zip(client_supplier_id=None)
    export_id = "export-provisional-1"
    scope = f"provisional_client_id={CLIENT_ID}"
    preview_path = (
        f"/api/v3/inventories/{INVENTORY_ID}/local-inventory-packages/preview?{scope}"
    )
    preview_resp = client.post(
        preview_path,
        files={"file": ("pkg.zip", BytesIO(zip_bytes), "application/zip")},
    )
    assert preview_resp.status_code == 200, preview_resp.text
    body = preview_resp.json()
    assert body["export_id"] == export_id
    assert body["aisle_will_be_created"] is True

    confirm_resp = client.post(
        f"/api/v3/inventories/{INVENTORY_ID}/local-inventory-packages/confirm?{scope}",
        json={
            "export_id": export_id,
            "conflict_policy": "SKIP",
            "client_supplier_id": None,
        },
    )
    assert confirm_resp.status_code == 200, confirm_resp.text
    confirmed = confirm_resp.json()
    assert confirmed["status"] == "CONFIRMED"