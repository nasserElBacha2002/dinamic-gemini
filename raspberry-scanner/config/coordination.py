"""Process-wide locks coordinating config import, catalog updates, and selection."""

from __future__ import annotations

import threading

# Local inventory registration: CONFIG_CATALOG_LOCK only.
# Offline import: CONFIG_CATALOG_LOCK then offline_package._PACKAGE_IMPORT_LOCK.
CONFIG_CATALOG_LOCK = threading.Lock()