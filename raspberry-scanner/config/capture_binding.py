"""Capture-session operational binding (recognition + inventory freeze lifecycle)."""

from __future__ import annotations

from typing import Callable

CAPTURE_TERMINAL_STATES = frozenset({"FINISHED", "IDLE", "EXPORT_FAILED"})


def should_release_capture_freeze(capture_state: str | None) -> bool:
    state = (capture_state or "").strip().upper()
    return state in CAPTURE_TERMINAL_STATES


def release_capture_freeze_if_terminal(
    capture_state: str | None,
    *,
    end_recognition_freeze: Callable[[], None],
    clear_inventory_freeze: Callable[[], None],
) -> bool:
    if not should_release_capture_freeze(capture_state):
        return False
    end_recognition_freeze()
    clear_inventory_freeze()
    return True
