"""Publish auth must resolve the requested aisle when usernames are shared."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.application.services.mediamtx_auth_service import MediaMtxAuthService
from src.domain.live_stream.entities import LiveChannelCredentials
from src.infrastructure.repositories.memory_live_stream_repository import MemoryLiveStreamRepository

FIXED_USER = "shared-publisher"
FIXED_PASSWORD = "unit-test-publish-password"
FIRST_PATH = "live/inv-a/01"
SECOND_PATH = "live/inv-a/02"
BLOCKED_PATH = "live/inv-a/03"


@pytest.fixture(params=[(FIRST_PATH, SECOND_PATH), (SECOND_PATH, FIRST_PATH)])
def service(request: pytest.FixtureRequest) -> MediaMtxAuthService:
    repo = MemoryLiveStreamRepository()
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    for path in (BLOCKED_PATH, *request.param):
        aisle = path.rsplit("/", 1)[-1]
        repo.upsert_channel_credentials(
            LiveChannelCredentials(
                id=aisle,
                inventory_id="inv-a",
                canonical_aisle_code=aisle,
                channel_slug=aisle,
                mediamtx_path=path,
                publish_username=FIXED_USER,
                publish_password_hash="",
                read_username=f"viewer-{aisle}",
                read_password_hash="",
                created_by_principal_id="admin",
                created_at=now,
                updated_at=now,
                publish_blocked_at=now if path == BLOCKED_PATH else None,
            )
        )
    # The username index returns the last inserted aisle, simulating SQL
    # choosing a single row even when the request targets another aisle.
    by_user = repo.find_channel_credentials_by_publish_user(FIXED_USER)
    assert by_user is not None and by_user.mediamtx_path == request.param[-1]
    return MediaMtxAuthService(
        repo=repo,
        server_secret="unit-test-secret",
        enabled=True,
        fixed_publish_username=FIXED_USER,
        fixed_publish_password=FIXED_PASSWORD,
    )


def test_shared_publisher_can_publish_to_both_aisles(service: MediaMtxAuthService) -> None:
    for path in (FIRST_PATH, SECOND_PATH):
        assert service.authorize(
            username=FIXED_USER, password=FIXED_PASSWORD, path=path, action="publish"
        ).allowed


@pytest.mark.parametrize(
    ("path", "username", "password"),
    [
        ("live/other-inventory/01", FIXED_USER, FIXED_PASSWORD),
        ("live/inv-a/unknown", FIXED_USER, FIXED_PASSWORD),
        (FIRST_PATH, FIXED_USER, "wrong-password"),
        (FIRST_PATH, "wrong-user", FIXED_PASSWORD),
        (BLOCKED_PATH, FIXED_USER, FIXED_PASSWORD),
    ],
)
def test_shared_publisher_denies_invalid_requests(
    service: MediaMtxAuthService, path: str, username: str, password: str
) -> None:
    assert not service.authorize(
        username=username, password=password, path=path, action="publish"
    ).allowed
