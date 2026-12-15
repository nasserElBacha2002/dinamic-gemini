"""Read auth must resolve channel by path when usernames are shared."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from src.application.services.mediamtx_auth_service import MediaMtxAuthService
from src.domain.live_stream.entities import LiveChannelCredentials
from src.infrastructure.repositories.memory_live_stream_repository import MemoryLiveStreamRepository

FIXED_USER = "shared-viewer"
FIXED_PASS = "shared-read-pass"


def _channel(path: str) -> LiveChannelCredentials:
    now = datetime.now(timezone.utc)
    slug = path.split("/")[-1]
    return LiveChannelCredentials(
        id=str(uuid4()),
        inventory_id="inv-1",
        canonical_aisle_code=slug,
        channel_slug=slug,
        mediamtx_path=path,
        publish_username=FIXED_USER,
        publish_password_hash="",
        read_username=FIXED_USER,
        read_password_hash="",
        created_by_principal_id="admin",
        created_at=now,
        updated_at=now,
    )


def test_read_auth_uses_path_when_read_username_is_shared() -> None:
    repo = MemoryLiveStreamRepository()
    first = _channel("live/inv-a/01")
    second = _channel("live/inv-a/02")
    repo.upsert_channel_credentials(first)
    repo.upsert_channel_credentials(second)
    svc = MediaMtxAuthService(
        repo=repo,
        server_secret="secret",
        enabled=True,
        fixed_read_username=FIXED_USER,
        fixed_read_password=FIXED_PASS,
    )
    assert svc.authorize(
        username=FIXED_USER,
        password=FIXED_PASS,
        path=second.mediamtx_path,
        action="read",
    ).allowed
    assert not svc.authorize(
        username=FIXED_USER,
        password=FIXED_PASS,
        path="live/inv-a/unknown",
        action="read",
    ).allowed
