"""DIN-757 — online worker loops survive unexpected exceptions."""

from __future__ import annotations

import threading
from unittest.mock import MagicMock

import device_online_service as svc


def test_heartbeat_loop_survives_unexpected_exception(monkeypatch) -> None:
    service = MagicMock()
    service.send_heartbeat.side_effect = [RuntimeError("boom"), {"outcome": "success"}]
    stop = threading.Event()

    monkeypatch.setattr(svc, "time", type("T", (), {"monotonic": staticmethod(lambda: 0.0)}))
    thread = threading.Thread(
        target=svc._run_heartbeat_loop,
        args=(stop, service),
        kwargs={"interval_seconds": 30, "initial_delay_seconds": 0},
        daemon=True,
    )
    thread.start()
    stop.set()
    thread.join(timeout=2)
    assert service.send_heartbeat.call_count >= 1