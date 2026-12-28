"""Pytest hooks for Raspberry scanner test isolation."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest
from scanner_test_isolation import cleanup_all_registered_scanner_stacks


@pytest.fixture(autouse=True)
def _isolate_scanner_module_state() -> None:
    yield
    cleanup_all_registered_scanner_stacks()
