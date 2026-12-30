"""SQL vs memory repository construction for core and client/supplier domains (Phase C3).

Callers pass :meth:`~src.runtime.app_container.AppContainer._build_sql_repository_or_memory`
bound as ``build_repo``; this module does not resolve backend mode or cache instances.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol, TypeVar, cast

from src.application.ports.code_scan_repository import CodeScanRepository
from src.application.ports.live_stream_repository import LiveStreamRepository
from src.application.ports.local_csv_import_repository import LocalCsvImportRepository
from src.application.ports.mobile_preliminary_detection_repository import (
    MobilePreliminaryDetectionRepository,
)
from src.application.ports.preliminary_detection_reconciliation_repository import (
    PreliminaryDetectionReconciliationRepository,
)
from src.application.ports.raspberry_scanner_repository import RaspberryScannerRepository
from src.application.ports.repositories import (
    AisleRepository,
    ClientRepository,
    ClientSupplierRepository,
    EvidenceRepository,
    InventoryRepository,
    JobRepository,
    PositionRepository,
    ProductRecordRepository,
    ResultEvidenceRepository,
    ReviewActionRepository,
    SourceAssetRepository,
    SupplierPromptConfigRepository,
    SupplierReferenceImageRepository,
)
from src.database.sqlserver import SqlServerClient

_RepoT = TypeVar("_RepoT")


class BuildSqlOrMemory(Protocol[_RepoT]):
    """Shape of :meth:`AppContainer._build_sql_repository_or_memory` (bound method, no ``self``)."""

    def __call__(
        self,
        *,
        backend_info_name: str,
        sql_error_subject: str,
        build_sql: Callable[[SqlServerClient], _RepoT],
        build_memory: Callable[[], _RepoT],
    ) -> _RepoT: ...


def build_inventory_repository(
    build_repo: BuildSqlOrMemory[InventoryRepository],
) -> InventoryRepository:
    def _sql(client: SqlServerClient) -> InventoryRepository:
        from src.infrastructure.repositories.sql_inventory_repository import SqlInventoryRepository

        return SqlInventoryRepository(client)

    def _memory() -> InventoryRepository:
        from src.infrastructure.repositories.memory_inventory_repository import (
            MemoryInventoryRepository,
        )

        return MemoryInventoryRepository()

    return build_repo(
        backend_info_name="InventoryRepository",
        sql_error_subject="repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_live_stream_repository(
    build_repo: BuildSqlOrMemory[LiveStreamRepository],
) -> LiveStreamRepository:
    def _sql(client: SqlServerClient) -> LiveStreamRepository:
        from src.infrastructure.repositories.sql_live_stream_repository import (
            SqlLiveStreamRepository,
        )

        return SqlLiveStreamRepository(client)

    def _memory() -> LiveStreamRepository:
        from src.infrastructure.repositories.memory_live_stream_repository import (
            MemoryLiveStreamRepository,
        )

        return MemoryLiveStreamRepository()

    return build_repo(
        backend_info_name="LiveStreamRepository",
        sql_error_subject="live stream repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_local_csv_import_repository(
    build_repo: BuildSqlOrMemory[LocalCsvImportRepository],
) -> LocalCsvImportRepository:
    def _sql(client: SqlServerClient) -> LocalCsvImportRepository:
        from src.infrastructure.repositories.sql_local_csv_import_repository import (
            SqlLocalCsvImportRepository,
        )

        return SqlLocalCsvImportRepository(client)

    def _memory() -> LocalCsvImportRepository:
        from src.infrastructure.repositories.memory_local_csv_import_repository import (
            MemoryLocalCsvImportRepository,
        )

        return MemoryLocalCsvImportRepository()

    return build_repo(
        backend_info_name="LocalCsvImportRepository",
        sql_error_subject="local CSV import repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_raspberry_scanner_repository(
    build_repo: BuildSqlOrMemory,
) -> RaspberryScannerRepository:
    def _sql(client: SqlServerClient) -> RaspberryScannerRepository:
        from src.infrastructure.repositories.sql_raspberry_scanner_repository import (
            SqlRaspberryScannerRepository,
        )

        return SqlRaspberryScannerRepository(client)

    def _memory() -> RaspberryScannerRepository:
        from src.infrastructure.repositories.memory_raspberry_scanner_repository import (
            MemoryRaspberryScannerRepository,
        )

        return MemoryRaspberryScannerRepository()

    return cast(
        RaspberryScannerRepository,
        build_repo(
            backend_info_name="RaspberryScannerRepository",
            sql_error_subject="raspberry scanner repo",
            build_sql=_sql,
            build_memory=_memory,
        ),
    )


def build_local_inventory_package_repository(
    build_repo: BuildSqlOrMemory,
    *,
    csv_import_repo: LocalCsvImportRepository,
):
    from src.application.ports.local_inventory_package_repository import (
        LocalInventoryPackageRepository,
    )

    def _sql(client: SqlServerClient) -> LocalInventoryPackageRepository:
        from src.infrastructure.repositories.sql_local_inventory_package_repository import (
            SqlLocalInventoryPackageRepository,
        )

        return SqlLocalInventoryPackageRepository(client, csv_import_repo=csv_import_repo)

    def _memory() -> LocalInventoryPackageRepository:
        from src.infrastructure.repositories.memory_local_inventory_package_repository import (
            MemoryLocalInventoryPackageRepository,
        )

        return MemoryLocalInventoryPackageRepository(csv_import_repo=csv_import_repo)

    return build_repo(
        backend_info_name="LocalInventoryPackageRepository",
        sql_error_subject="local inventory package repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_client_repository(build_repo: BuildSqlOrMemory[ClientRepository]) -> ClientRepository:
    def _sql(client: SqlServerClient) -> ClientRepository:
        from src.infrastructure.repositories.sql_client_repository import SqlClientRepository

        return SqlClientRepository(client)

    def _memory() -> ClientRepository:
        from src.infrastructure.repositories.memory_client_repository import MemoryClientRepository

        return MemoryClientRepository()

    return build_repo(
        backend_info_name="ClientRepository",
        sql_error_subject="client repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_client_supplier_repository(
    build_repo: BuildSqlOrMemory[ClientSupplierRepository],
) -> ClientSupplierRepository:
    def _sql(client: SqlServerClient) -> ClientSupplierRepository:
        from src.infrastructure.repositories.sql_client_supplier_repository import (
            SqlClientSupplierRepository,
        )

        return SqlClientSupplierRepository(client)

    def _memory() -> ClientSupplierRepository:
        from src.infrastructure.repositories.memory_client_supplier_repository import (
            MemoryClientSupplierRepository,
        )

        return MemoryClientSupplierRepository()

    return build_repo(
        backend_info_name="ClientSupplierRepository",
        sql_error_subject="client_supplier repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_aisle_repository(build_repo: BuildSqlOrMemory[AisleRepository]) -> AisleRepository:
    def _sql(client: SqlServerClient) -> AisleRepository:
        from src.infrastructure.repositories.sql_aisle_repository import SqlAisleRepository

        return SqlAisleRepository(client)

    def _memory() -> AisleRepository:
        from src.infrastructure.repositories.memory_aisle_repository import MemoryAisleRepository

        return MemoryAisleRepository()

    return build_repo(
        backend_info_name="AisleRepository",
        sql_error_subject="aisle repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_job_repository(build_repo: BuildSqlOrMemory[JobRepository]) -> JobRepository:
    def _sql(client: SqlServerClient) -> JobRepository:
        from src.infrastructure.repositories.sql_job_repository import SqlJobRepository

        return SqlJobRepository(client)

    def _memory() -> JobRepository:
        from src.infrastructure.repositories.memory_job_repository import MemoryJobRepository

        return MemoryJobRepository()

    return build_repo(
        backend_info_name="JobRepository",
        sql_error_subject="job repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_source_asset_repository(
    build_repo: BuildSqlOrMemory[SourceAssetRepository],
) -> SourceAssetRepository:
    def _sql(client: SqlServerClient) -> SourceAssetRepository:
        from src.infrastructure.repositories.sql_source_asset_repository import (
            SqlSourceAssetRepository,
        )

        return SqlSourceAssetRepository(client)

    def _memory() -> SourceAssetRepository:
        from src.infrastructure.repositories.memory_source_asset_repository import (
            MemorySourceAssetRepository,
        )

        return MemorySourceAssetRepository()

    return build_repo(
        backend_info_name="SourceAssetRepository",
        sql_error_subject="source_asset repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_supplier_reference_image_repository(
    build_repo: BuildSqlOrMemory[SupplierReferenceImageRepository],
) -> SupplierReferenceImageRepository:
    def _sql(client: SqlServerClient) -> SupplierReferenceImageRepository:
        from src.infrastructure.repositories.sql_supplier_reference_image_repository import (
            SqlSupplierReferenceImageRepository,
        )

        return SqlSupplierReferenceImageRepository(client)

    def _memory() -> SupplierReferenceImageRepository:
        from src.infrastructure.repositories.memory_supplier_reference_image_repository import (
            MemorySupplierReferenceImageRepository,
        )

        return MemorySupplierReferenceImageRepository()

    return build_repo(
        backend_info_name="SupplierReferenceImageRepository",
        sql_error_subject="supplier_reference_image repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_supplier_extraction_profile_repository(build_repo: BuildSqlOrMemory):
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_supplier_extraction_profile_repository import (
            SqlSupplierExtractionProfileRepository,
        )

        return SqlSupplierExtractionProfileRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_supplier_extraction_profile_repository import (
            MemorySupplierExtractionProfileRepository,
        )

        return MemorySupplierExtractionProfileRepository()

    return build_repo(
        backend_info_name="SupplierExtractionProfileRepository",
        sql_error_subject="supplier_extraction_profile repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_client_supplier_label_profile_repository(build_repo: BuildSqlOrMemory):
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_client_supplier_label_profile_repository import (
            SqlClientSupplierLabelProfileRepository,
        )

        return SqlClientSupplierLabelProfileRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_client_supplier_label_profile_repository import (
            MemoryClientSupplierLabelProfileRepository,
        )

        return MemoryClientSupplierLabelProfileRepository()

    return build_repo(
        backend_info_name="ClientSupplierLabelProfileRepository",
        sql_error_subject="client_supplier_label_profile repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_supplier_reference_annotation_repository(build_repo: BuildSqlOrMemory):
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_supplier_extraction_profile_repository import (
            SqlSupplierReferenceAnnotationRepository,
        )

        return SqlSupplierReferenceAnnotationRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_supplier_extraction_profile_repository import (
            MemorySupplierReferenceAnnotationRepository,
        )

        return MemorySupplierReferenceAnnotationRepository()

    return build_repo(
        backend_info_name="SupplierReferenceAnnotationRepository",
        sql_error_subject="supplier_reference_annotation repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_supplier_prompt_config_repository(
    build_repo: BuildSqlOrMemory[SupplierPromptConfigRepository],
) -> SupplierPromptConfigRepository:
    def _sql(client: SqlServerClient) -> SupplierPromptConfigRepository:
        from src.infrastructure.repositories.sql_supplier_prompt_config_repository import (
            SqlSupplierPromptConfigRepository,
        )

        return SqlSupplierPromptConfigRepository(client)

    def _memory() -> SupplierPromptConfigRepository:
        from src.infrastructure.repositories.memory_supplier_prompt_config_repository import (
            MemorySupplierPromptConfigRepository,
        )

        return MemorySupplierPromptConfigRepository()

    return build_repo(
        backend_info_name="SupplierPromptConfigRepository",
        sql_error_subject="supplier_prompt_config repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_position_repository(
    build_repo: BuildSqlOrMemory[PositionRepository],
) -> PositionRepository:
    def _sql(client: SqlServerClient) -> PositionRepository:
        from src.infrastructure.repositories.sql_position_repository import SqlPositionRepository

        return SqlPositionRepository(client)

    def _memory() -> PositionRepository:
        from src.infrastructure.repositories.memory_position_repository import (
            MemoryPositionRepository,
        )

        return MemoryPositionRepository()

    return build_repo(
        backend_info_name="PositionRepository",
        sql_error_subject="position repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_product_record_repository(
    build_repo: BuildSqlOrMemory[ProductRecordRepository],
) -> ProductRecordRepository:
    def _sql(client: SqlServerClient) -> ProductRecordRepository:
        from src.infrastructure.repositories.sql_product_record_repository import (
            SqlProductRecordRepository,
        )

        return SqlProductRecordRepository(client)

    def _memory() -> ProductRecordRepository:
        from src.infrastructure.repositories.memory_product_record_repository import (
            MemoryProductRecordRepository,
        )

        return MemoryProductRecordRepository()

    return build_repo(
        backend_info_name="ProductRecordRepository",
        sql_error_subject="product_record repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_evidence_repository(
    build_repo: BuildSqlOrMemory[EvidenceRepository],
) -> EvidenceRepository:
    def _sql(client: SqlServerClient) -> EvidenceRepository:
        from src.infrastructure.repositories.sql_evidence_repository import SqlEvidenceRepository

        return SqlEvidenceRepository(client)

    def _memory() -> EvidenceRepository:
        from src.infrastructure.repositories.memory_evidence_repository import (
            MemoryEvidenceRepository,
        )

        return MemoryEvidenceRepository()

    return build_repo(
        backend_info_name="EvidenceRepository",
        sql_error_subject="evidence repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_result_evidence_repository(
    build_repo: BuildSqlOrMemory[ResultEvidenceRepository],
) -> ResultEvidenceRepository:
    def _sql(client: SqlServerClient) -> ResultEvidenceRepository:
        from src.infrastructure.repositories.sql_result_evidence_repository import (
            SqlResultEvidenceRepository,
        )

        return SqlResultEvidenceRepository(client)

    def _memory() -> ResultEvidenceRepository:
        from src.infrastructure.repositories.memory_result_evidence_repository import (
            MemoryResultEvidenceRepository,
        )

        return MemoryResultEvidenceRepository()

    return build_repo(
        backend_info_name="ResultEvidenceRepository",
        sql_error_subject="result_evidence repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_review_action_repository(
    build_repo: BuildSqlOrMemory[ReviewActionRepository],
) -> ReviewActionRepository:
    def _sql(client: SqlServerClient) -> ReviewActionRepository:
        from src.infrastructure.repositories.sql_review_action_repository import (
            SqlReviewActionRepository,
        )

        return SqlReviewActionRepository(client)

    def _memory() -> ReviewActionRepository:
        from src.infrastructure.repositories.memory_review_action_repository import (
            MemoryReviewActionRepository,
        )

        return MemoryReviewActionRepository()

    return build_repo(
        backend_info_name="ReviewActionRepository",
        sql_error_subject="review_action repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_code_scan_repository(
    build_repo: BuildSqlOrMemory[CodeScanRepository],
) -> CodeScanRepository:
    def _sql(client: SqlServerClient) -> CodeScanRepository:
        from src.infrastructure.repositories.sql_code_scan_repository import SqlCodeScanRepository

        return SqlCodeScanRepository(client)

    def _memory() -> CodeScanRepository:
        from src.infrastructure.repositories.memory_code_scan_repository import (
            MemoryCodeScanRepository,
        )

        return MemoryCodeScanRepository()

    return build_repo(
        backend_info_name="CodeScanRepository",
        sql_error_subject="code_scan repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_mobile_preliminary_detection_repository(
    build_repo: BuildSqlOrMemory[MobilePreliminaryDetectionRepository],
) -> MobilePreliminaryDetectionRepository:
    def _sql(client: SqlServerClient) -> MobilePreliminaryDetectionRepository:
        from src.infrastructure.repositories.sql_mobile_preliminary_detection_repository import (
            SqlMobilePreliminaryDetectionRepository,
        )

        return SqlMobilePreliminaryDetectionRepository(client)

    def _memory() -> MobilePreliminaryDetectionRepository:
        from src.infrastructure.repositories.memory_mobile_preliminary_detection_repository import (
            MemoryMobilePreliminaryDetectionRepository,
        )

        return MemoryMobilePreliminaryDetectionRepository()

    return build_repo(
        backend_info_name="MobilePreliminaryDetectionRepository",
        sql_error_subject="mobile_preliminary_detection repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_authoritative_local_code_scan_repository(
    build_repo: BuildSqlOrMemory,
):
    from src.application.ports.authoritative_local_code_scan_repository import (
        AuthoritativeLocalCodeScanRepository,
    )

    def _sql(client: SqlServerClient) -> AuthoritativeLocalCodeScanRepository:
        from src.infrastructure.repositories.sql_authoritative_local_code_scan_repository import (
            SqlAuthoritativeLocalCodeScanRepository,
        )

        return SqlAuthoritativeLocalCodeScanRepository(client)

    def _memory() -> AuthoritativeLocalCodeScanRepository:
        from src.infrastructure.repositories.memory_authoritative_local_code_scan_repository import (
            MemoryAuthoritativeLocalCodeScanRepository,
        )

        return MemoryAuthoritativeLocalCodeScanRepository()

    return build_repo(
        backend_info_name="AuthoritativeLocalCodeScanRepository",
        sql_error_subject="authoritative_local_code_scan repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_authoritative_aisle_finalization_repository(
    build_repo: BuildSqlOrMemory,
):
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_authoritative_aisle_finalization_repository import (
            SqlAuthoritativeAisleFinalizationRepository,
        )

        return SqlAuthoritativeAisleFinalizationRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_authoritative_aisle_finalization_repository import (
            MemoryAuthoritativeAisleFinalizationRepository,
        )

        return MemoryAuthoritativeAisleFinalizationRepository()

    return build_repo(
        backend_info_name="AuthoritativeAisleFinalizationRepository",
        sql_error_subject="authoritative_aisle_finalization repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_server_reprocess_repository(build_repo: BuildSqlOrMemory):
    """SQL when backend is SQL; memory only for explicit memory/test backends."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_server_reprocess_repository import (
            SqlServerReprocessRepository,
        )

        return SqlServerReprocessRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_server_reprocess_repository import (
            MemoryServerReprocessRepository,
        )

        return MemoryServerReprocessRepository()

    return build_repo(
        backend_info_name="ServerReprocessRepository",
        sql_error_subject="server_reprocess repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_aisle_revision_repository(build_repo: BuildSqlOrMemory):
    """aisle revisions + position versions."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_aisle_revision_repository import (
            SqlAisleRevisionRepository,
        )

        return SqlAisleRevisionRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_aisle_revision_repository import (
            MemoryAisleRevisionRepository,
        )

        return MemoryAisleRevisionRepository()

    return build_repo(
        backend_info_name="AisleRevisionRepository",
        sql_error_subject="aisle_revision repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_preliminary_detection_reconciliation_repository(
    build_repo: BuildSqlOrMemory[PreliminaryDetectionReconciliationRepository],
) -> PreliminaryDetectionReconciliationRepository:
    def _sql(client: SqlServerClient) -> PreliminaryDetectionReconciliationRepository:
        from src.infrastructure.repositories.sql_preliminary_detection_reconciliation_repository import (
            SqlPreliminaryDetectionReconciliationRepository,
        )

        return SqlPreliminaryDetectionReconciliationRepository(client)

    def _memory() -> PreliminaryDetectionReconciliationRepository:
        from src.infrastructure.repositories.memory_preliminary_detection_reconciliation_repository import (
            MemoryPreliminaryDetectionReconciliationRepository,
        )

        return MemoryPreliminaryDetectionReconciliationRepository()

    return build_repo(
        backend_info_name="PreliminaryDetectionReconciliationRepository",
        sql_error_subject="preliminary_detection_reconciliation repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_ordered_capture_session_repository(
    build_repo: BuildSqlOrMemory,
):
    """positioning: ordered capture sessions (mobile sequence spine)."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_ordered_capture_session_repository import (
            SqlOrderedCaptureSessionRepository,
        )

        return SqlOrderedCaptureSessionRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_ordered_capture_session_repository import (
            MemoryOrderedCaptureSessionRepository,
        )

        return MemoryOrderedCaptureSessionRepository()

    return build_repo(
        backend_info_name="OrderedCaptureSessionRepository",
        sql_error_subject="ordered_capture_session repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_aisle_location_repository(
    build_repo: BuildSqlOrMemory,
):
    """positioning: physical aisle locations."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_aisle_location_repository import (
            SqlAisleLocationRepository,
        )

        return SqlAisleLocationRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_aisle_location_repository import (
            MemoryAisleLocationRepository,
        )

        return MemoryAisleLocationRepository()

    return build_repo(
        backend_info_name="AisleLocationRepository",
        sql_error_subject="aisle_location repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_aisle_location_label_repository(
    build_repo: BuildSqlOrMemory,
):
    """positioning: aisle location labels."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_aisle_location_repository import (
            SqlAisleLocationLabelRepository,
        )

        return SqlAisleLocationLabelRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_aisle_location_repository import (
            MemoryAisleLocationLabelRepository,
        )

        return MemoryAisleLocationLabelRepository()

    return build_repo(
        backend_info_name="AisleLocationLabelRepository",
        sql_error_subject="aisle_location_label repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_aisle_location_label_artifact_repository(
    build_repo: BuildSqlOrMemory,
):
    """positioning: rendered label artifacts."""

    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_aisle_location_repository import (
            SqlAisleLocationLabelArtifactRepository,
        )

        return SqlAisleLocationLabelArtifactRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_aisle_location_repository import (
            MemoryAisleLocationLabelArtifactRepository,
        )

        return MemoryAisleLocationLabelArtifactRepository()

    return build_repo(
        backend_info_name="AisleLocationLabelArtifactRepository",
        sql_error_subject="aisle_location_label_artifact repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_client_position_label_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_client_position_label_repository import (
            SqlClientPositionLabelRepository,
        )

        return SqlClientPositionLabelRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_client_position_label_repository import (
            MemoryClientPositionLabelRepository,
        )

        return MemoryClientPositionLabelRepository()

    return build_repo(
        backend_info_name="ClientPositionLabelRepository",
        sql_error_subject="client_position_label repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_label_portal_account_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_label_portal_repositories import (
            SqlLabelPortalAccountRepository,
        )

        return SqlLabelPortalAccountRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_label_portal_repositories import (
            MemoryLabelPortalAccountRepository,
        )

        return MemoryLabelPortalAccountRepository()

    return build_repo(
        backend_info_name="LabelPortalAccountRepository",
        sql_error_subject="label_portal_account repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_label_portal_user_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_label_portal_repositories import (
            SqlLabelPortalUserRepository,
        )

        return SqlLabelPortalUserRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_label_portal_repositories import (
            MemoryLabelPortalUserRepository,
        )

        return MemoryLabelPortalUserRepository()

    return build_repo(
        backend_info_name="LabelPortalUserRepository",
        sql_error_subject="label_portal_user repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_issued_product_label_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_issued_product_label_repository import (
            SqlIssuedProductLabelRepository,
        )

        return SqlIssuedProductLabelRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_issued_product_label_repository import (
            MemoryIssuedProductLabelRepository,
        )

        return MemoryIssuedProductLabelRepository()

    return build_repo(
        backend_info_name="IssuedProductLabelRepository",
        sql_error_subject="issued_product_label repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_manual_position_override_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_manual_position_override_repository import (
            SqlManualPositionOverrideRepository,
        )

        return SqlManualPositionOverrideRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_manual_position_override_repository import (
            MemoryManualPositionOverrideRepository,
        )

        return MemoryManualPositionOverrideRepository()

    return build_repo(
        backend_info_name="ManualPositionOverrideRepository",
        sql_error_subject="manual position override repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_image_position_label_detection_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_image_position_label_detection_repository import (
            SqlImagePositionLabelDetectionRepository,
        )

        return SqlImagePositionLabelDetectionRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_image_position_label_detection_repository import (
            MemoryImagePositionLabelDetectionRepository,
        )

        return MemoryImagePositionLabelDetectionRepository()

    return build_repo(
        backend_info_name="ImagePositionLabelDetectionRepository",
        sql_error_subject="image_position_label_detection repo",
        build_sql=_sql,
        build_memory=_memory,
    )


def build_position_reconciliation_repository(
    build_repo: BuildSqlOrMemory[_RepoT],
) -> _RepoT:
    def _sql(client: SqlServerClient):
        from src.infrastructure.repositories.sql_position_reconciliation_repository import (
            SqlPositionReconciliationRepository,
        )

        return SqlPositionReconciliationRepository(client)

    def _memory():
        from src.infrastructure.repositories.memory_position_reconciliation_repository import (
            MemoryPositionReconciliationRepository,
        )

        return MemoryPositionReconciliationRepository()

    return build_repo(
        backend_info_name="PositionReconciliationRepository",
        sql_error_subject="position_reconciliation repo",
        build_sql=_sql,
        build_memory=_memory,
    )
