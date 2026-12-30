import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  FormControl,
  FormControlLabel,
  FormHelperText,
  InputLabel,
  LinearProgress,
  MenuItem,
  Radio,
  RadioGroup,
  Select,
  Stack,
  Typography,
} from '@mui/material';
import {
  confirmLocalInventoryPackage,
  uploadLocalInventoryPackage,
  type LocalInventoryPackageRequestScope,
  type PackageUploadProgress,
} from '../../../api/localInventoryPackagesApi';
import {
  confirmDinamicScannerTxtImport,
  isTxtImportFile,
  isZipImportFile,
  previewDinamicScannerTxtImport,
} from '../../../api/dinamicScannerTxtImportsApi';
import type {
  DinamicScannerTxtImportResponse,
  ImportInventorySuccess,
  LocalInventoryPackageResponse,
} from '../../../api/types';
import { ApiError } from '../../../api/types';
import { readStoredPackageManifestHint } from '../../../api/localInventoryPackageManifest';
import { resolveApiErrorMessage } from '../../../utils/apiErrors';
import BaseDialog from '../../../components/ui/BaseDialog';
import { useClientSuppliers } from '../../../hooks/useClients';

export type ImportDestinationMode = 'from_package' | 'existing';

export interface ImportLocalInventoryPackagePickerOption {
  id: string;
  name: string;
  client_id?: string | null;
  client_name?: string | null;
}

export interface ImportLocalInventoryPackageDialogProps {
  open: boolean;
  inventoryId: string;
  inventoryClientId?: string | null;
  /** Optional map of aisle_id → display label (usually aisle code). */
  aisleLabelById?: Record<string, string>;
  /** When true (e.g. inventories list), user can materialize a provisional inventory from the ZIP manifest. */
  allowCreateFromPackage?: boolean;
  existingInventoryOptions?: ImportLocalInventoryPackagePickerOption[];
  preferredExistingInventoryId?: string;
  onClose: () => void;
  onSuccess?: (result: ImportInventorySuccess) => void;
}

type ConflictPolicy = 'SKIP' | 'REJECT';

type ImportPreview =
  | { kind: 'zip'; data: LocalInventoryPackageResponse }
  | { kind: 'txt'; data: DinamicScannerTxtImportResponse };

function invalidImportFile(file: File): boolean {
  return !isZipImportFile(file) && !isTxtImportFile(file);
}

export default function ImportLocalInventoryPackageDialog({
  open,
  inventoryId,
  inventoryClientId,
  aisleLabelById,
  allowCreateFromPackage = false,
  existingInventoryOptions,
  preferredExistingInventoryId,
  onClose,
  onSuccess,
}: ImportLocalInventoryPackageDialogProps) {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement>(null);
  const lockedInventoryId = inventoryId.trim();
  const showDestinationChoice = allowCreateFromPackage && !lockedInventoryId;
  const [destinationMode, setDestinationMode] = useState<ImportDestinationMode>(
    showDestinationChoice ? 'from_package' : 'existing'
  );
  const [existingInventoryId, setExistingInventoryId] = useState('');
  const [packageManifestInventoryId, setPackageManifestInventoryId] = useState('');
  const [packageManifestName, setPackageManifestName] = useState('');
  const [packageManifestProvisional, setPackageManifestProvisional] = useState(false);
  const [packageManifestClientId, setPackageManifestClientId] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('SKIP');
  const [busy, setBusy] = useState<'preview' | 'confirm' | null>(null);
  const [uploadProgress, setUploadProgress] = useState<PackageUploadProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedSupplierId, setSelectedSupplierId] = useState('');
  const [supplierValidationError, setSupplierValidationError] = useState('');
  const effectiveInventoryId =
    destinationMode === 'from_package'
      ? packageManifestInventoryId.trim()
      : lockedInventoryId || existingInventoryId.trim();
  const packageRequestScope = useMemo((): LocalInventoryPackageRequestScope | undefined => {
    if (destinationMode !== 'from_package') return undefined;
    const provisionalClientId = packageManifestClientId.trim();
    return provisionalClientId ? { provisionalClientId } : undefined;
  }, [destinationMode, packageManifestClientId]);
  const selectedExistingInventory = useMemo(
    () => existingInventoryOptions?.find((inv) => inv.id === existingInventoryId.trim()),
    [existingInventoryId, existingInventoryOptions]
  );
  const clientId = (
    destinationMode === 'from_package'
      ? packageManifestClientId
      : inventoryClientId?.trim() ||
        selectedExistingInventory?.client_id?.trim() ||
        ''
  ).trim() || undefined;
  const suppliersQuery = useClientSuppliers(
    clientId,
    { page: 1, page_size: 200 },
    { enabled: open && Boolean(clientId) }
  );
  const suppliers = useMemo(
    () => suppliersQuery.data?.items ?? [],
    [suppliersQuery.data?.items]
  );

  useEffect(() => {
    if (!open) return;
    setDestinationMode(showDestinationChoice ? 'from_package' : 'existing');
    setExistingInventoryId(preferredExistingInventoryId?.trim() ?? '');
    setPackageManifestInventoryId('');
    setPackageManifestName('');
    setPackageManifestProvisional(false);
    setPackageManifestClientId('');
    setFile(null);
    setPreview(null);
    setConflictPolicy('SKIP');
    setBusy(null);
    setError(null);
    setSelectedSupplierId('');
    setSupplierValidationError('');
    if (inputRef.current) inputRef.current.value = '';
  }, [open, preferredExistingInventoryId, showDestinationChoice]);

  const zipFreeAisleCapture =
    preview?.kind === 'zip' &&
    Boolean(preview.data.aisle_will_be_created) &&
    !preview.data.manifest_client_supplier_id?.trim();

  useEffect(() => {
    if (!open) return;
    if (zipFreeAisleCapture) {
      if (selectedSupplierId && !suppliers.some((supplier) => supplier.id === selectedSupplierId)) {
        setSelectedSupplierId('');
      }
      return;
    }
    if (suppliers.length === 1) {
      setSelectedSupplierId(suppliers[0].id);
      return;
    }
    if (selectedSupplierId && !suppliers.some((supplier) => supplier.id === selectedSupplierId)) {
      setSelectedSupplierId('');
    }
  }, [open, selectedSupplierId, suppliers, zipFreeAisleCapture]);

  useEffect(() => {
    if (!open || preview?.kind !== 'zip') return;
    const fromManifest = preview.data.manifest_client_supplier_id?.trim();
    if (!fromManifest) return;
    if (suppliers.some((supplier) => supplier.id === fromManifest)) {
      setSelectedSupplierId(fromManifest);
    }
  }, [open, preview, suppliers]);

  const handleClose = () => {
    if (busy) return;
    onClose();
  };

  const applyManifestHint = async (next: File | null) => {
    setPackageManifestInventoryId('');
    setPackageManifestName('');
    setPackageManifestProvisional(false);
    setPackageManifestClientId('');
    if (!next || !isZipImportFile(next)) return;
    const hint = await readStoredPackageManifestHint(next);
    if (hint?.inventory_id) setPackageManifestInventoryId(hint.inventory_id);
    if (hint?.inventory_name) setPackageManifestName(hint.inventory_name);
    setPackageManifestProvisional(Boolean(hint?.inventory_provisional));
    if (hint?.client_id) setPackageManifestClientId(hint.client_id);
  };

  const handlePreview = async () => {
    if (!file) {
      setError(t('inventory.import_package.file_required'));
      return;
    }
    if (invalidImportFile(file)) {
      setError(t('inventory.import_package.invalid_file_type'));
      return;
    }
    if (destinationMode === 'from_package' && isTxtImportFile(file)) {
      setError(t('inventory.import_package.from_package_txt_unsupported'));
      return;
    }
    if (!effectiveInventoryId) {
      setError(
        destinationMode === 'from_package'
          ? t('inventory.import_package.from_package_zip_required')
          : t('inventory.import_package.existing_inventory_required')
      );
      return;
    }
    if (destinationMode === 'from_package' && !packageRequestScope?.provisionalClientId) {
      setError(t('inventory.import_package.from_package_client_required'));
      return;
    }
    setError(null);
    setBusy('preview');
    try {
      if (isTxtImportFile(file)) {
        const result = await previewDinamicScannerTxtImport(effectiveInventoryId, file);
        setPreview({ kind: 'txt', data: result });
      } else {
        const result = await uploadLocalInventoryPackage(
          effectiveInventoryId,
          file,
          setUploadProgress,
          packageRequestScope
        );
        setPreview({ kind: 'zip', data: result });
      }
    } catch (e) {
      setPreview(null);
      if (
        e instanceof ApiError &&
        e.data?.code === 'LOCAL_INVENTORY_PACKAGE_INVENTORY_MISMATCH' &&
        typeof e.data.detail === 'string' &&
        e.data.detail.trim()
      ) {
        // Prefer server detail (includes package vs path inventory ids) for diagnosis.
        setError(
          `${t('inventory.import_package.errors.inventory_mismatch')} ${e.data.detail.trim()}`,
        );
      } else {
        setError(
          resolveApiErrorMessage(
            e instanceof ApiError ? e : new ApiError(String(e)),
            'inventory.import_package.preview_error'
          )
        );
      }
    } finally {
      setUploadProgress(null);
      setBusy(null);
    }
  };

  const handleConfirm = async () => {
    if (!preview) return;
    setError(null);
    setBusy('confirm');
    try {
      if (preview.kind === 'txt') {
        if (preview.data.aisle_will_be_created && !selectedSupplierId) {
          setSupplierValidationError(t('inventory.import_package.supplier_required'));
          return;
        }
        const result = await confirmDinamicScannerTxtImport(effectiveInventoryId, {
          export_id: preview.data.csv_import.export_id,
          conflict_policy: conflictPolicy,
          client_supplier_id: selectedSupplierId || undefined,
        });
        onSuccess?.({ kind: 'txt', data: result });
      } else {
        const zipSupplierId = preview.data.aisle_will_be_created
          ? selectedSupplierId.trim() || preview.data.manifest_client_supplier_id?.trim() || ''
          : '';
        const result = await confirmLocalInventoryPackage(
          effectiveInventoryId,
          {
            export_id: preview.data.export_id,
            conflict_policy: conflictPolicy,
            ...(preview.data.aisle_will_be_created
              ? { client_supplier_id: zipSupplierId || null }
              : {}),
          },
          undefined,
          packageRequestScope
        );
        onSuccess?.({ kind: 'zip', data: result });
      }
      onClose();
    } catch (e) {
      setError(
        resolveApiErrorMessage(
          e instanceof ApiError ? e : new ApiError(String(e)),
          'inventory.import_package.confirm_error'
        )
      );
    } finally {
      setBusy(null);
    }
  };

  const csv =
    preview?.kind === 'zip'
      ? preview.data.csv_import
      : preview?.kind === 'txt'
        ? preview.data.csv_import
        : null;
  const rejectedSample =
    csv?.rows.filter((r) => r.status === 'REJECTED').slice(0, 5) ?? [];
  const reviewRowsSample =
    csv?.rows
      .filter((r) => r.status !== 'REJECTED' && (r.requires_review || r.error_code === 'PHOTO_ASSOCIATION_LATE'))
      .slice(0, 5) ?? [];
  const exportId =
    preview?.kind === 'zip' ? preview.data.export_id : preview?.data.csv_import.export_id;
  const aisleId =
    preview?.kind === 'zip'
      ? preview.data.aisle_id
      : preview?.kind === 'txt'
        ? preview.data.aisle_id
        : null;
  const aisleWillBeCreated =
    preview?.kind === 'txt'
      ? preview.data.aisle_will_be_created
      : preview?.kind === 'zip'
        ? Boolean(preview.data.aisle_will_be_created)
        : false;
  const aisleLabel =
    preview?.kind === 'txt'
      ? preview.data.aisle_code
      : preview?.kind === 'zip'
        ? preview.data.aisle_code ??
          (aisleId ? aisleLabelById?.[aisleId] ?? aisleId : null)
        : aisleId
          ? aisleLabelById?.[aisleId] ?? aisleId
          : null;

  return (
    <BaseDialog
      open={open}
      onClose={handleClose}
      title={t('inventory.import_package.title')}
      description={t('inventory.import_package.subtitle')}
      maxWidth="sm"
      actions={
        <>
          <Button onClick={handleClose} disabled={Boolean(busy)}>
            {t('common.cancel')}
          </Button>
          {!preview ? (
            <Button
              variant="contained"
              onClick={() => void handlePreview()}
              disabled={!file || busy === 'preview' || !effectiveInventoryId}
              data-testid="import-package-preview"
              startIcon={busy === 'preview' ? <CircularProgress size={16} color="inherit" /> : undefined}
            >
              {busy === 'preview'
                ? t('inventory.import_package.previewing')
                : t('inventory.import_package.preview')}
            </Button>
          ) : (
            <Button
              variant="contained"
              onClick={() => void handleConfirm()}
              disabled={busy === 'confirm'}
              data-testid="import-package-confirm"
              startIcon={busy === 'confirm' ? <CircularProgress size={16} color="inherit" /> : undefined}
            >
              {busy === 'confirm'
                ? t('inventory.import_package.confirming')
                : t('inventory.import_package.confirm')}
            </Button>
          )}
        </>
      }
    >
      <Stack spacing={2}>
        <Typography variant="body2" color="text.secondary">
          {t('inventory.import_package.help')}
        </Typography>

        {showDestinationChoice ? (
          <FormControl component="fieldset" disabled={Boolean(busy)}>
            <Typography variant="subtitle2" component="legend" sx={{ mb: 0.5 }}>
              {t('inventory.import_package.destination_legend')}
            </Typography>
            <RadioGroup
              value={destinationMode}
              onChange={(e) => {
                setDestinationMode(e.target.value as ImportDestinationMode);
                setPreview(null);
                setError(null);
              }}
            >
              <FormControlLabel
                value="from_package"
                control={<Radio size="small" />}
                label={t('inventory.import_package.destination_from_package')}
              />
              <FormControlLabel
                value="existing"
                control={<Radio size="small" />}
                label={t('inventory.import_package.destination_existing')}
              />
            </RadioGroup>
          </FormControl>
        ) : null}

        {showDestinationChoice && destinationMode === 'existing' ? (
          <FormControl fullWidth size="small">
            <InputLabel id="import-existing-inventory">
              {t('inventory.import_package.existing_inventory_label')}
            </InputLabel>
            <Select
              labelId="import-existing-inventory"
              label={t('inventory.import_package.existing_inventory_label')}
              value={existingInventoryId}
              onChange={(e) => {
                setExistingInventoryId(e.target.value);
                setPreview(null);
              }}
              disabled={Boolean(busy)}
            >
              {(existingInventoryOptions ?? []).map((inv) => (
                <MenuItem key={inv.id} value={inv.id}>
                  {inv.name}
                  {inv.client_name ? ` · ${inv.client_name}` : ''}
                </MenuItem>
              ))}
            </Select>
          </FormControl>
        ) : null}

        {showDestinationChoice &&
        destinationMode === 'from_package' &&
        packageManifestInventoryId ? (
          <Alert severity="info" data-testid="import-package-from-manifest-hint">
            {packageManifestProvisional
              ? t('inventory.import_package.from_package_provisional_hint', {
                  name: packageManifestName || packageManifestInventoryId,
                  inventoryId: packageManifestInventoryId,
                })
              : t('inventory.import_package.from_package_manifest_hint', {
                  name: packageManifestName || packageManifestInventoryId,
                  inventoryId: packageManifestInventoryId,
                })}
          </Alert>
        ) : null}

        <Button variant="outlined" component="label" disabled={Boolean(busy)} data-testid="import-package-pick-file">
          {file ? file.name : t('inventory.import_package.choose_file')}
          <input
            ref={inputRef}
            hidden
            type="file"
            accept=".zip,.txt,application/zip,text/plain"
            onChange={(e) => {
              const next = e.target.files?.[0] ?? null;
              setFile(next);
              setPreview(null);
              setSelectedSupplierId('');
              setSupplierValidationError('');
              void applyManifestHint(next);
              setError(
                next && invalidImportFile(next)
                  ? t('inventory.import_package.invalid_file_type')
                  : null
              );
            }}
          />
        </Button>

        {uploadProgress ? (
          <Box>
            <LinearProgress
              aria-label={t('inventory.import_package.upload_progress_label')}
              variant="determinate"
              value={(100 * uploadProgress.sentBytes) / uploadProgress.totalBytes}
            />
            <Typography variant="body2" role="status">
              {t('inventory.import_package.upload_progress', {
                block: uploadProgress.block,
                count: uploadProgress.totalBlocks,
                sent: (uploadProgress.sentBytes / 1e6).toFixed(1),
                total: (uploadProgress.totalBytes / 1e6).toFixed(1),
                speed: (uploadProgress.bytesPerSecond / 1e6).toFixed(1),
              })}
              {uploadProgress.attempt > 1 && ` · ${t('inventory.import_package.upload_retry', {
                block: uploadProgress.block,
                attempt: uploadProgress.attempt,
              })}`}
            </Typography>
          </Box>
        ) : null}

        {error ? (
          <Alert severity="error" data-testid="import-package-error">
            {error}
          </Alert>
        ) : null}

        {preview ? (
          <Box data-testid="import-package-preview-summary">
            <Alert severity="info" sx={{ mb: 1.5 }}>
              {preview.kind === 'zip' ? (
                t('inventory.import_package.preview_ready', {
                  exportId,
                  photos: preview.data.included_photo_count,
                  valid: csv?.valid_rows ?? 0,
                  total: csv?.total_rows ?? 0,
                  rejected: csv?.rejected_rows ?? 0,
                })
              ) : (
                t('inventory.import_package.preview_ready_txt', {
                  exportId,
                  aisle: preview.data.aisle_code,
                  positions: preview.data.positions_imported,
                  products: preview.data.products_imported,
                  omitted: preview.data.omitted_records,
                  valid: csv?.valid_rows ?? 0,
                  total: csv?.total_rows ?? 0,
                  rejected: csv?.rejected_rows ?? 0,
                })
              )}
              {aisleLabel ? (
                <Typography component="div" variant="body2" sx={{ mt: 0.75 }}>
                  {aisleWillBeCreated
                    ? t('inventory.import_package.preview_aisle_created', { aisle: aisleLabel })
                    : t('inventory.import_package.preview_aisle', { aisle: aisleLabel })}
                </Typography>
              ) : null}
            </Alert>
            {preview.kind === 'txt' && preview.data.parse_warnings.length > 0 ? (
              <Alert severity="warning" sx={{ mb: 1.5 }}>
                {t('inventory.import_package.txt_warnings_hint')}
                <Box component="ul" sx={{ m: 0, pl: 2 }}>
                  {preview.data.parse_warnings.slice(0, 5).map((warning) => (
                    <li key={warning}>{warning}</li>
                  ))}
                </Box>
              </Alert>
            ) : null}
            {aisleWillBeCreated ? (
              <FormControl
                fullWidth
                size="small"
                sx={{ mb: 1.5 }}
                error={suppliersQuery.isError || Boolean(supplierValidationError)}
              >
                <InputLabel id="import-package-supplier">
                  {t('inventory.import_package.supplier_label')}
                </InputLabel>
                <Select
                  labelId="import-package-supplier"
                  label={t('inventory.import_package.supplier_label')}
                  value={selectedSupplierId}
                  onChange={(e) => {
                    setSelectedSupplierId(e.target.value);
                    setSupplierValidationError('');
                  }}
                  disabled={Boolean(busy) || suppliersQuery.isLoading || suppliersQuery.isError}
                >
                  <MenuItem value="" disabled={!zipFreeAisleCapture}>
                    {zipFreeAisleCapture
                      ? t('inventory.import_package.supplier_none_free_capture')
                      : t('inventory.import_package.supplier_placeholder')}
                  </MenuItem>
                  {suppliers.map((supplier) => (
                    <MenuItem key={supplier.id} value={supplier.id}>
                      {supplier.name}
                    </MenuItem>
                  ))}
                </Select>
                <FormHelperText>
                  {supplierValidationError || (suppliersQuery.isLoading
                    ? t('inventory.import_package.supplier_loading')
                    : suppliersQuery.isError
                      ? t('inventory.import_package.supplier_load_error')
                      : suppliers.length === 0
                        ? t('inventory.import_package.supplier_empty')
                        : zipFreeAisleCapture
                          ? t('inventory.import_package.supplier_optional_helper')
                          : t('inventory.import_package.supplier_helper'))}
                </FormHelperText>
              </FormControl>
            ) : null}
            <FormControl fullWidth size="small" sx={{ mb: 1.5 }}>
              <InputLabel id="import-conflict-policy">
                {t('inventory.import_package.conflict_policy')}
              </InputLabel>
              <Select
                labelId="import-conflict-policy"
                label={t('inventory.import_package.conflict_policy')}
                value={conflictPolicy}
                onChange={(e) => setConflictPolicy(e.target.value as ConflictPolicy)}
                disabled={Boolean(busy)}
              >
                <MenuItem value="SKIP">{t('inventory.import_package.conflict_skip')}</MenuItem>
                <MenuItem value="REJECT">{t('inventory.import_package.conflict_reject')}</MenuItem>
              </Select>
            </FormControl>
            {reviewRowsSample.length > 0 ? (
              <Alert severity="warning">
                {t('inventory.import_package.review_rows_hint')}
                <Box component="ul" sx={{ m: 0, pl: 2 }}>
                  {reviewRowsSample.map((row) => (
                    <li key={row.row_number}>
                      #{row.row_number}:{' '}
                      {row.error_code === 'PHOTO_ASSOCIATION_LATE'
                        ? t('inventory.import_package.photo_association_late_row')
                        : row.notes?.trim() ||
                          row.validation_warnings.join(', ') ||
                          row.error_code ||
                          t('inventory.import_package.review_row_generic')}
                    </li>
                  ))}
                </Box>
              </Alert>
            ) : null}
            {rejectedSample.length > 0 ? (
              <Alert severity="warning">
                {t('inventory.import_package.rejected_hint')}
                <Box component="ul" sx={{ m: 0, pl: 2 }}>
                  {rejectedSample.map((row) => (
                    <li key={row.row_number}>
                      #{row.row_number}: {row.validation_errors.join(', ') || row.status}
                    </li>
                  ))}
                </Box>
              </Alert>
            ) : null}
            <Button
              size="small"
              onClick={() => {
                setPreview(null);
                setError(null);
              }}
              disabled={Boolean(busy)}
            >
              {t('inventory.import_package.choose_other')}
            </Button>
          </Box>
        ) : null}
      </Stack>
    </BaseDialog>
  );
}
