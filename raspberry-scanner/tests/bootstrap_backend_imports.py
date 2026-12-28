"""Install minimal backend test shims when optional deps are missing locally."""

from __future__ import annotations

import sys
import types

try:
    import typing_extensions  # noqa: F401
except ImportError:
    from typing import TypedDict

    shim = types.ModuleType("typing_extensions")
    shim.TypedDict = TypedDict
    sys.modules["typing_extensions"] = shim