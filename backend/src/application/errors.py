"""
Shared application-layer exceptions — v3.0.

Raised by use cases; mapped to HTTP by the API layer.
Import from here instead of defining in a single use case module.
"""

from __future__ import annotations

from src.domain.aisle_identification.modes import (
    InvalidPersistedIdentificationModeError as InvalidPersistedIdentificationModeError,
)


class AisleNotFoundError(Exception):
    """Raised when the aisle does not exist or does not belong to the given inventory."""


class AisleInactiveError(Exception):
    """Raised when an operation requires an active aisle but the aisle is soft-deactivated."""


class ActiveJobExistsError(Exception):
    """Raised when the aisle already has a job in QUEUED or RUNNING state."""


class WorkerLaunchFailedError(RuntimeError):
    """Raised after the job has been marked FAILED with failure_code WORKER_LAUNCH_FAILED."""

    failure_code = "WORKER_LAUNCH_FAILED"

    def __init__(self, message: str, *, job_id: str | None = None) -> None:
        super().__init__(message)
        self.job_id = job_id


class FencingConfigurationError(RuntimeError):
    """Lease is present but no UoW fence and no JobRepository assert are available (fail-closed)."""

    def __init__(
        self,
        message: str = "Lease fencing required but neither UoW fence nor job_repo assert is available",
        *,
        job_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.job_id = job_id


class DownloadCapacityExceededError(Exception):
    """Too many concurrent Observability artifact downloads."""

    def __init__(self, message: str = "Download capacity exceeded; retry later") -> None:
        super().__init__(message)


class InventoryNotFoundError(Exception):
    """Raised when the parent inventory does not exist."""


class ClientNotFoundError(Exception):
    """Raised when a client does not exist."""


class PlatformOnlyOperationError(Exception):
    """Raised when a company-scoped principal attempts a platform-only operation."""


class RepositoryRowMappingError(ValueError):
    """Persisted row violates repository mapping invariants (status/timestamps/etc.)."""


class InventorySoftDeleteConsistencyError(RuntimeError):
    """Soft-delete wrote rows then observed an inconsistent UPDATE/OUTPUT outcome.

    Must abort the transaction (standalone rollback or UoW propagation). Does not
    embed inventory ids — safe for logs and HTTP mapping without ID leakage.
    """

    error_code = "INVENTORY_SOFT_DELETE_CONSISTENCY"

    def __init__(
        self,
        message: str = (
            "Inventory soft-delete consistency failure after write; transaction must abort"
        ),
    ) -> None:
        super().__init__(message)


class InvalidClientNameError(Exception):
    """Raised when client name is missing or invalid."""


class IdempotentJobInconsistencyError(Exception):
    """Raised when an idempotency key matched a job id that cannot be loaded."""


class ClientSupplierNotFoundError(Exception):
    """Raised when a client supplier does not exist in the scoped client."""


class InventoryClientRequiredForSupplierError(Exception):
    """Raised when assigning a supplier to an inventory that has no client association."""


class ClientSupplierRequiredForAisleError(Exception):
    """Raised when creating an aisle under a client-oriented inventory without a supplier."""


class InventoryClientRequiredForAisleError(Exception):
    """Raised when creating an aisle under a legacy inventory that has no client association."""


class ClientSupplierClientMismatchError(Exception):
    """Raised when supplier.client_id does not match inventory.client_id."""


class InvalidClientSupplierNameError(Exception):
    """Raised when supplier name is missing or invalid."""


class DuplicateClientSupplierNameError(Exception):
    """Raised when a supplier with the same name already exists under a client."""


class DuplicateAisleCodeError(Exception):
    """Raised when an aisle with the same code already exists in the inventory."""


class UnsupportedAssetTypeError(Exception):
    """Raised when an uploaded file has a content type that is not image/* or video/*."""


class DuplicateUploadIdempotencyKeyError(Exception):
    """Raised on a concurrent-insert race for the same (aisle_id, upload_batch_id, client_file_id).

    The unique index ``UQ_source_assets_aisle_upload_batch_client`` is the source of truth;
    callers should treat this as "another request already persisted this file" and fetch the
    existing row via ``get_by_upload_idempotency_key`` instead of failing the upload.
    """


class EmptyUploadError(Exception):
    """Raised when no files are provided for an aisle asset upload."""


class NoSourceAssetsForCodeScanError(Exception):
    """Raised when a code scan is requested but the aisle has no persisted SourceAsset rows."""


class CodeScanDisabledError(Exception):
    """Raised when aisle code scan is disabled via configuration."""


class CodeScanMaxAssetsExceededError(Exception):
    """Raised when an aisle exceeds the configured max assets per code scan run."""


class CodeScanScannerUnavailableError(Exception):
    """Raised when pyzbar/libzbar is not installed or cannot load in this runtime."""


class CodeScanExportNoRunError(Exception):
    """Raised when a code scan export is requested but no latest run exists for the aisle."""


class CodeScanExportUnsupportedTypeError(Exception):
    """Raised when export type is not detections, unmatched, or summary."""


class CodeScanExportUnsupportedFormatError(Exception):
    """Raised when export format is not csv."""


class NoSourceAssetsForAisleProcessingError(Exception):
    """Raised when aisle processing is requested but the aisle has no persisted SourceAsset rows."""


class SourceAssetNotFoundForAisleError(Exception):
    """Raised when a source asset id is unknown or does not belong to the scoped aisle."""


class AisleSourceAssetMutationBlockedError(Exception):
    """Raised when aisle source assets cannot be changed while an active processing job exists."""


class ZeroByteFileError(Exception):
    """Raised when an uploaded file has size zero or negative (empty file not allowed)."""


class SupplierReferenceImageNotFoundError(Exception):
    """Raised when the requested supplier reference image does not exist or is not owned by the supplier."""


class SupplierPromptConfigNotFoundError(Exception):
    """Raised when a supplier prompt config does not exist or is out of the requested supplier scope."""


class SupplierPromptConfigInvalidProviderError(Exception):
    """Raised when provider_name is empty or not supported."""


class SupplierPromptConfigInvalidModelError(Exception):
    """Raised when model_name is not valid for the selected provider."""


class SupplierPromptConfigEmptyInstructionsError(Exception):
    """Raised when instructions_text is empty or blank."""


class SupplierPromptConfigInvalidScopeError(Exception):
    """Raised when prompt-config scope filters are inconsistent (e.g. model without provider)."""


class SupplierPromptConfigActivationFailedError(Exception):
    """Raised when prompt-config activation does not return an activated row."""


class SupplierExtractionProfileNotFoundError(Exception):
    """Raised when an extraction profile does not exist or is out of supplier scope."""


class SupplierExtractionProfileInvalidConfigurationError(Exception):
    """Raised when extraction profile configuration JSON fails validation."""


class SupplierExtractionProfileActivationFailedError(Exception):
    """Raised when extraction profile activation fails."""


class SupplierExtractionProfileRowVersionConflictError(Exception):
    """Raised when optimistic row_version does not match on activation."""


class SupplierExtractionProfileVersionConflictError(Exception):
    """Raised when concurrent create/clone hits unique (client, supplier, version)."""


class StrategyDisabledError(Exception):
    """Raised when a processing strategy / feature flag is disabled."""


class LegacyProcessingModeNotAllowedError(ValueError):
    """Raised when LEGACY_LLM or INTERNAL_OCR is set on new configs or process overrides."""

    def __init__(self, mode: str, *, context: str = "configuration") -> None:
        self.code = "LEGACY_PROCESSING_MODE_NOT_ALLOWED_FOR_NEW_CONFIGURATION"
        self.mode = mode
        self.context = context
        super().__init__(
            f"{self.code}: {mode} is not allowed for new {context}; "
            f"use CODE_SCAN or inherit (null). INTERNAL_OCR is retired for new work."
        )


class ProcessingObservabilityDisabledError(Exception):
    """Raised when observability mutations are disabled."""


class IdempotencyKeyReusedError(Exception):
    """Same Idempotency-Key with a different payload (409)."""


class IdempotencyInProgressError(Exception):
    """Same Idempotency-Key while a prior attempt is still in progress (409)."""


class DurableCommandMissingError(Exception):
    """Raised when a mutation could not persist a durable command."""


class PositionNotFoundError(Exception):
    """Raised when the position does not exist or does not belong to the given aisle."""


class PositionDeletedError(Exception):
    """Raised when a review action is attempted on a position that is already logically deleted."""


class PositionMergeValidationError(Exception):
    """Raised when operator position merge input fails validation (HTTP 422)."""


class PositionMergeConflictError(Exception):
    """Raised when operator position merge cannot proceed due to domain conflicts (HTTP 409)."""


class PositionMergeStalePreviewError(Exception):
    """Raised when confirm preview_token no longer matches loaded rows (HTTP 409)."""


class ReviewMutationNotAllowedError(Exception):
    """Raised when a review mutation targets a position outside the operational result slice."""


class ProductNotFoundError(Exception):
    """Raised when the product does not exist or does not belong to the given position."""


class MergeJobScopeAmbiguousError(Exception):
    """Raised when manual merge cannot infer a single job scope (multi-run aisle without job_id)."""


class JobNotFoundError(Exception):
    """Raised when an inventory job id does not exist."""


class JobDoesNotBelongToAisleError(Exception):
    """Raised when a job exists but is not scoped to the given aisle."""


class PositionResultContextMismatchError(Exception):
    """Raised when a position row does not belong to the resolved result context.

    Typical cause: default read slice (operational or legacy) does not match ``position.job_id``;
    client must pass an explicit ``job_id`` matching that row or fix the operational pointer.
    """


class UnknownProcessingProviderError(Exception):
    """Raised when the client requests a pipeline provider key that is not registered."""


class DeprecatedProcessingProviderError(Exception):
    """Raised when the client requests a registered but inactive (deprecated) pipeline provider."""


class ProcessingProviderNotConfiguredError(Exception):
    """Raised when the client explicitly selects a provider that is missing required credentials."""


class InvalidProcessingModelError(Exception):
    """Raised when model_name is not in the catalog for the selected provider."""


class InvalidProcessingPromptKeyError(Exception):
    """Raised when prompt_key is not a registered hybrid prompt profile."""


class ProcessingProviderIncompatibleWithJobError(Exception):
    """Raised when provider/model capabilities do not satisfy the job type."""

    def __init__(
        self,
        message: str,
        *,
        provider_key: str | None = None,
        model_name: str | None = None,
        resolved_provider_key: str | None = None,
        job_kind: str | None = None,
    ) -> None:
        super().__init__(message)
        self.provider_key = provider_key
        self.model_name = model_name
        self.resolved_provider_key = resolved_provider_key
        self.job_kind = job_kind


class JobPromotionNotAllowedError(Exception):
    """Raised when a benchmark run cannot be promoted to operational (wrong scope, state, or type)."""


class BenchmarkCompareJobsMustDifferError(Exception):
    """Raised when compare is requested with identical job ids (invalid benchmark pair)."""


class BenchmarkRequiresTestInventoryError(Exception):
    """Raised when a benchmark / compare / promote feature is used on a production inventory."""

    def __init__(
        self, message: str = "This feature is only available for test inventories."
    ) -> None:
        super().__init__(message)


class BenchmarkCompareManyInvalidSelectionError(Exception):
    """Raised when compare-many job selection is invalid (size, uniqueness, baseline membership)."""


class AnalyticsScopeValidationError(Exception):
    """Raised when analytics filters combine ``inventory_id`` and ``aisle_id`` inconsistently."""


class CaptureSessionNotFoundError(Exception):
    """Raised when a capture session is missing or not scoped to the requested inventory/aisle."""


class OpenCaptureSessionExistsError(Exception):
    """Raised when creating a session would exceed the allowed number of open sessions for the aisle."""


class CaptureSessionInvalidStateError(Exception):
    """Raised when a session lifecycle transition is not allowed for the current status."""


class CaptureSessionNotAcceptingUploadsError(Exception):
    """Raised when staging uploads are blocked (terminal state, cancelled, or closed session)."""


class CaptureSessionDuplicateItemContentError(Exception):
    """Raised when the same content hash is already registered for this session (unique index)."""


class TooManyFilesPerUploadError(Exception):
    """Raised when a multipart upload request includes more files than allowed per batch."""


class CaptureSessionUploadBatchTooLargeError(TooManyFilesPerUploadError):
    """Raised when the number of files in one staging upload exceeds the configured cap."""


class CaptureSessionStagingFileTooLargeError(Exception):
    """Raised when a single staging upload exceeds the configured max upload size."""


class CaptureSessionStatusFilterInvalidError(Exception):
    """Raised when GET .../capture-sessions ``status`` query contains unknown or empty tokens."""


class CaptureSessionConfirmLedgerDuplicateError(Exception):
    """Raised when inserting a duplicate (session_id, idempotency_key) into the confirm ledger."""


class CaptureSessionInvalidClockOffsetError(Exception):
    """Raised when ``clock_offset_seconds`` is outside the configured safe range."""


class CaptureSessionPreviewNotAllowedError(Exception):
    """Raised when assignment preview cannot run for the current session state or scope."""


class CaptureSessionMaterializationNotAllowedError(Exception):
    """Raised when materialization cannot run for the current session state or item set."""


class CaptureSessionMaterializationFailedError(Exception):
    """Raised when materialization fails after entering the operation (storage/persistence/runtime)."""


class CaptureSessionAlreadyMaterializedError(Exception):
    """Raised when a session has already been materialized and a different idempotency key is used."""


class CaptureSessionInvalidIdempotencyKeyError(Exception):
    """Raised when materialization/confirm idempotency key is missing or invalid."""


class CaptureSessionGroupingNotAllowedError(Exception):
    """Raised when temporal grouping cannot run for the current session (not closed, terminal, etc.)."""


class CaptureSessionNoItemsForGroupingError(Exception):
    """Raised when no imported items with capture timestamps exist to form groups."""


class CaptureSessionGroupNotFoundError(Exception):
    """Raised when a temporal group id is unknown for the given capture session."""


class CaptureSessionGroupAlreadyAssignedError(Exception):
    """Raised when a group already has an aisle assignment (G4)."""


class CaptureSessionGroupAssignmentNotAllowedError(Exception):
    """Raised when aisle assignment to a group is not allowed for the current session state (G4)."""


class AisleNotFoundForAssignmentError(Exception):
    """Raised when the target aisle does not exist or does not belong to the session's inventory (G4)."""


class CaptureSessionGroupNotAssignedForMaterializationError(Exception):
    """Raised when materialize-group is called on a group that is still unassigned (G5)."""


class CaptureSessionGroupNotAssignedForPreviewError(Exception):
    """Raised when G6 group preview is requested before the temporal group is assigned to an aisle."""


class CaptureSessionGroupNotMaterializedForPreviewError(Exception):
    """Raised when G6 preview requires at least one materialized SourceAsset for the group (G6)."""


class CaptureSessionGroupIntegrityError(Exception):
    """G7 — defensive invariant violation (session/group/item linkage or preview/materialize scope)."""


class InputSnapshotPersistError(Exception):
    """Raised when persisting the job input snapshot fails and Observability requires it.

    ``code`` is a stable machine-readable identifier for API/log correlation
    (see ``OBSERVABILITY_INPUT_SNAPSHOT_REQUIRED``).
    """

    code = "INPUT_SNAPSHOT_PERSIST_FAILED"

    def __init__(self, message: str, *, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.cause = cause


class ManualResultAlreadyExistsError(Exception):
    """Raised when a manual coverage result already exists for (job_id, source_asset_id)."""


class ImageAlreadyHasResultsError(Exception):
    """Raised when manual coverage is requested but the image already has one or more results."""


class ImageResultLockTimeoutError(Exception):
    """Raised when the shared image-result applock cannot be acquired within the timeout."""


class PhotosJobRequiredError(Exception):
    """Raised when image-coverage / manual-result APIs are used on a non-photos job."""


class AssetNotInJobSnapshotError(Exception):
    """Raised when a source asset is not part of the job's job_source_assets snapshot."""


class ManualResultNotAllowedForAssetTypeError(Exception):
    """Raised when manual coverage is requested for a non-image / video snapshot asset."""


class ImageProcessingRepositoryUnavailableError(Exception):
    """Raised when image-processing SQL repos are required but unavailable.

    Fail-fast policy: when the app resolves a SQL repository backend, the image-processing
    bridge must not silently fall back to in-memory lease/state/attempt repositories (that
    would break cross-worker mutual exclusion). Raised instead of falling back.
    """


class AssetProcessingStateConcurrencyError(Exception):
    """Raised when an ownership-checked write to job_asset_processing_states affects 0 rows.

    Indicates the caller's ``(expected_version, worker_token)`` no longer matches the
    persisted row (lost race, expired lease, or already-finalized state).
    """


class JobProcessingLeaseNotAcquiredError(Exception):
    """Optional: raised by callers that require a lease and treat "not acquired" as fatal.

    ``AisleProcessingOrchestrator.process_with_legacy_batch`` does not raise this by default;
    it returns ``LegacyBatchOutcome(ok=False, skipped_busy=True)`` instead so callers can decide.
    """


class CodeScanPipelineMisconfiguredError(Exception):
    """Raised when the CODE_SCAN path is entered without a required collaborator.

    corrections: ``AisleProcessingOrchestrator.process_with_code_scan`` must never
    run without both a configured code-scan strategy AND a result persister — otherwise a
    RESOLVED_INTERNAL scan could never create a position (silent data loss) or the run would
    crash mid-loop. The executor catches this and fails the job/aisle deterministically.
    """


class AuthoritativeResultRepositoryUnavailableError(Exception):
    """Cannot read authoritative results (repo/DB unavailable)."""

    error_code = "AUTHORITATIVE_RESULT_REPOSITORY_UNAVAILABLE"


class AuthoritativeResultApplyFailedError(Exception):
    """Failed to persist position / finalize state from a local authoritative result."""

    error_code = "AUTHORITATIVE_RESULT_APPLY_FAILED"

    def __init__(self, message: str, *, asset_id: str | None = None) -> None:
        super().__init__(message)
        self.asset_id = asset_id


class AuthoritativeResultStateConflictError(Exception):
    """Asset already resolved by a non-local strategy, or CAS conflict."""

    error_code = "AUTHORITATIVE_RESULT_STATE_CONFLICT"

    def __init__(self, message: str, *, asset_id: str | None = None) -> None:
        super().__init__(message)
        self.asset_id = asset_id


class AuthoritativeSessionNotReadyError(Exception):
    """Raised when /process cannot start under authoritative local policy."""

    error_code = "AUTHORITATIVE_SESSION_NOT_READY"

    def __init__(self, message: str, *, reasons: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.reasons = reasons


# --- positioning foundation (ordered capture + aisle locations) ---


class OrderedCaptureSessionNotFoundError(Exception):
    def __init__(self, session_id: str) -> None:
        self.session_id = session_id
        super().__init__(f"Ordered capture session not found: {session_id}")


class OrderedCaptureSessionConflictError(Exception):
    def __init__(self, message: str, *, code: str = "ORDERED_CAPTURE_CONFLICT") -> None:
        self.code = code
        super().__init__(message)


class OrderedCaptureSealRejectedError(Exception):
    def __init__(self, message: str, *, reasons: list[str] | None = None) -> None:
        self.reasons = list(reasons or [])
        self.code = "CAPTURE_SESSION_SEAL_REJECTED"
        super().__init__(message)


class ProcessingRejectedUnsealedSessionError(Exception):
    def __init__(self, message: str) -> None:
        self.code = "PROCESSING_REJECTED_UNSEALED_SESSION"
        super().__init__(message)


class AisleLocationNotFoundError(Exception):
    def __init__(self, location_id: str) -> None:
        self.location_id = location_id
        super().__init__(f"Aisle location not found: {location_id}")


class AisleLocationConflictError(Exception):
    def __init__(self, message: str, *, code: str = "AISLE_LOCATION_CONFLICT") -> None:
        self.code = code
        super().__init__(message)


class AisleLocationLabelNotFoundError(Exception):
    def __init__(self, label_id: str) -> None:
        self.label_id = label_id
        super().__init__(f"Aisle location label not found: {label_id}")


class AisleLocationLabelConflictError(Exception):
    def __init__(self, message: str, *, code: str = "AISLE_LOCATION_LABEL_CONFLICT") -> None:
        self.code = code
        super().__init__(message)


class ClientPositionLabelNotFoundError(Exception):
    def __init__(self, label_id: str) -> None:
        self.label_id = label_id
        super().__init__(f"Position label not found: {label_id}")


class ClientPositionLabelConflictError(Exception):
    def __init__(self, message: str, *, code: str = "POSITION_LABEL_CONFLICT") -> None:
        self.code = code
        super().__init__(message)


class ProductLabelIdCollisionError(Exception):
    """Issued product label_id unique violation (infrastructure maps SQL 2627/2601)."""


class ProductLabelAlreadyClaimedError(Exception):
    """Inventory counted product label unique violation (infrastructure maps SQL)."""


class ProductLabelClaimRepositoryUnavailableError(RuntimeError):
    """Fail-closed: claim repository required when persisting D1 label_id."""


class ProductLabelIssueValidationError(Exception):
    """Client-facing validation failure when minting product labels (not internal bugs)."""

    def __init__(
        self, message: str, *, code: str = "PRODUCT_LABEL_ISSUE_INVALID"
    ) -> None:
        self.code = code
        super().__init__(message)


class ClientPositionLabelAccessDeniedError(Exception):
    def __init__(self, message: str = "Position label access denied") -> None:
        self.code = "POSITION_LABEL_ACCESS_DENIED"
        super().__init__(message)


class PositionLabelDetectionError(Exception):
    """Hard contract / context failure (not soft detection status rows)."""

    def __init__(self, message: str, *, code: str) -> None:
        self.code = code
        super().__init__(message)


class PositionLabelDetectionContextInvalidError(PositionLabelDetectionError):
    def __init__(
        self, message: str = "Position label detection context is invalid (missing client_id)"
    ) -> None:
        super().__init__(message, code="POSITION_LABEL_DETECTION_CONTEXT_INVALID")


class PositionLabelDetectionConfigurationError(PositionLabelDetectionError):
    def __init__(self, message: str = "Position label detection is misconfigured") -> None:
        super().__init__(message, code="POSITION_LABEL_DETECTION_CONFIGURATION_ERROR")


class PositionReconciliationError(Exception):
    """Base error for position reconciliation operations."""

    code = "POSITION_RECONCILIATION_FAILED"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        self.code = code or self.code
        super().__init__(message)


class PositionReconciliationNotReadyError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_NOT_READY"


class PositionReconciliationAlreadyRunningError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_ALREADY_RUNNING"


class PositionReconciliationInputChangedError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_INPUT_CHANGED"


class PositionReconciliationConcurrentUpdateError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_CONCURRENT_UPDATE"


class PositionReconciliationResultsIncompleteError(PositionReconciliationNotReadyError):
    code = "POSITION_RECONCILIATION_RESULTS_INCOMPLETE"


class PositionReconciliationDetectionsIncompleteError(PositionReconciliationNotReadyError):
    code = "POSITION_RECONCILIATION_DETECTIONS_INCOMPLETE"


class PositionReconciliationSessionMismatchError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_SESSION_MISMATCH"


class PositionReconciliationSequenceInvalidError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_SEQUENCE_INVALID"


class PositionReconciliationFailedError(PositionReconciliationError):
    code = "POSITION_RECONCILIATION_FAILED"


class PositionAssignmentNotFoundError(PositionReconciliationError):
    code = "POSITION_ASSIGNMENT_NOT_FOUND"


class PositionAssignmentAccessDeniedError(PositionReconciliationError):
    code = "POSITION_ASSIGNMENT_ACCESS_DENIED"


class LiveStreamDisabledError(Exception):
    """Raised when live stream integration is disabled."""


class LiveStreamNotPreparedError(Exception):
    """Raised when playback or public grant is requested before channel prepare."""


class LiveStreamGrantNotFoundError(Exception):
    """Raised when a public live grant is missing, expired, or revoked."""


class LiveStreamChannelCredentialsConflictError(Exception):
    """Raised when persisted live channel credentials violate DB uniqueness."""
