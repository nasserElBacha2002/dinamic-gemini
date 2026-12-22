"""Telemetry for synchronous package confirmation."""

import logging
from time import perf_counter

from src.observability.logging import log_structured

CONFIRM_LOGGERS = (
    "src.application.use_cases.inventories.manage_local_inventory_package",
    "src.infrastructure.repositories.sql_local_inventory_package_repository",
    "src.infrastructure.repositories.local_csv_inventory_result_writer",
    "src.infrastructure.database.sql_batch",
)


def configure_package_confirm_logging() -> None:
    for name in CONFIRM_LOGGERS:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        if not logger.hasHandlers():
            logger.addHandler(logging.StreamHandler())
            logger.propagate = False


def log_confirm_stage(
    logger: logging.Logger,
    stage: str,
    started: float,
    *,
    package_id: str,
    import_id: str,
) -> None:
    log_structured(
        logging.INFO,
        target_logger=logger,
        event="local_inventory_package_confirm",
        component="inventory_package",
        stage=stage,
        duration_ms=round((perf_counter() - started) * 1000, 1),
        package_id=package_id,
        import_id=import_id,
    )
