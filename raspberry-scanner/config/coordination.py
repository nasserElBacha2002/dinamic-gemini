"""Process-wide locks coordinating config import, catalog updates, and selection."""

from __future__ import annotations

import threading

# Held briefly around atomic snapshot+catalog imports and catalog registration.
CONFIG_CATALOG_LOCK = threading.Lock()