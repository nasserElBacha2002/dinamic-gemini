"""DIN-687 — prepare multiple aisles with shared fixed RTMP/HLS credentials."""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from src.application.dto.access_principal import AccessPrincipal
from src.application.ports.clock import Clock
from src.application.services.live_stream_mediamtx_control import LiveStreamMediaMtxControl
from src.application.services.live_stream_status_service import LiveStreamStatusService
from src.application.use_cases.live_stream.manage_live_stream import ManageLiveStreamUseCase
from src.domain.inventory.entities import Inventory, InventoryProcessingMode, InventoryStatus
from src.infrastructure.repositories.memory_inventory_repository import MemoryInventoryRepository
from src.infrastructure.repositories.memory_live_stream_repository import MemoryLiveStreamRepository

FIXED_USER = "shared-pub"
FIXED_PASS = "shared-secret-rotation-pending"


class _FixedClock(Clock):
    def __init__(self, instant: datetime) -> None:
        self._instant = instant

    def now(self) -> datetime:
        return self._instant


def _use_case(
    *,
    inv_repo: MemoryInventoryRepository,
    live_repo: MemoryLiveStreamRepository,
    now: datetime,
) -> ManageLiveStreamUseCase:
    return ManageLiveStreamUseCase(
        inventory_repo=inv_repo,
        aisle_repo=None,
        live_repo=live_repo,
        clock=_FixedClock(now),
        enabled=True,
        server_secret="unit-test-secret",
        rtmp_publish_base_url="rtmp://127.0.0.1:1935",
        hls_public_base_url="http://127.0.0.1:8888",
        status_service=LiveStreamStatusService(api_base_url=None),
        mediamtx_control=LiveStreamMediaMtxControl(api_base_url=None),
        public_link_base_url="http://localhost:5173",
        public_grant_default_ttl_hours=24,
        fixed_publish_username=FIXED_USER,
        fixed_publish_password=FIXED_PASS,
        fixed_read_username=FIXED_USER,
        fixed_read_password=FIXED_PASS,
    )


def _save_inventory(inv_repo: MemoryInventoryRepository, name: str) -> str:
    inv_id = str(uuid4())
    now = datetime.now(timezone.utc)
    inv_repo.save(
        Inventory(
            id=inv_id,
            name=name,
            client_id="c1",
            status=InventoryStatus.DRAFT,
            processing_mode=InventoryProcessingMode.PRODUCTION,
            created_at=now,
            updated_at=now,
        )
    )
    return inv_id


def test_prepare_two_new_aisles_same_inventory_shared_credentials() -> None:
    live_repo = MemoryLiveStreamRepository()
    inv_repo = MemoryInventoryRepository()
    inv_id = _save_inventory(inv_repo, "inv-a")
    now = datetime.now(timezone.utc)
    uc = _use_case(inv_repo=inv_repo, live_repo=live_repo, now=now)
    principal = AccessPrincipal(
        actor_id="admin", client_id="c1", roles=frozenset({"admin"}), is_platform=True
    )
    first = uc.prepare_channel(inventory_id=inv_id, aisle_code="P1", principal=principal)
    second = uc.prepare_channel(inventory_id=inv_id, aisle_code="P2", principal=principal)

    assert first.publish_username == FIXED_USER
    assert second.publish_username == FIXED_USER
    assert first.channel.mediamtx_path != second.channel.mediamtx_path

    creds_p1 = live_repo.get_channel_credentials(
        inventory_id=inv_id, channel_slug=first.channel.channel_slug
    )
    creds_p2 = live_repo.get_channel_credentials(
        inventory_id=inv_id, channel_slug=second.channel.channel_slug
    )
    assert creds_p1 is not None and creds_p2 is not None
    assert creds_p1.read_username == creds_p2.read_username == FIXED_USER


def test_prepare_new_aisles_across_inventories_shared_credentials() -> None:
    live_repo = MemoryLiveStreamRepository()
    inv_repo = MemoryInventoryRepository()
    inv_a = _save_inventory(inv_repo, "inv-a")
    inv_b = _save_inventory(inv_repo, "inv-b")
    now = datetime.now(timezone.utc)
    uc = _use_case(inv_repo=inv_repo, live_repo=live_repo, now=now)
    principal = AccessPrincipal(
        actor_id="admin", client_id="c1", roles=frozenset({"admin"}), is_platform=True
    )
    uc.prepare_channel(inventory_id=inv_a, aisle_code="A1", principal=principal)
    uc.prepare_channel(inventory_id=inv_b, aisle_code="B1", principal=principal)
    assert len(live_repo.list_channel_credentials_for_inventory(inv_a)) == 1
    assert len(live_repo.list_channel_credentials_for_inventory(inv_b)) == 1
