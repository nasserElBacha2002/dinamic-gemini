import { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Box,
  Button,
  CircularProgress,
  FormControl,
  FormHelperText,
  InputLabel,
  LinearProgress,
  MenuItem,
  Select,
  Stack,
  Typography,
} from '@mui/material';
import {
  confirmLocalInventoryPackage,
  uploadLocalInventoryPackage,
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
import { resolveApiErrorMessage } from '../../../utils/apiErrors';
import BaseDialog from '../../../components/ui/BaseDialog';
import { useClientSuppliers } from '../../../hooks/useClients';

export interface ImportLocalInventoryPackageDialogProps {
  open: boolean;
  inventoryId: string;
  inventoryClientId?: string | null;
  /** Optional map of aisle_id → display label (usually aisle code). */
  aisleLabelById?: Record<string, string>;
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
  onClose,
  onSuccess,
}: ImportLocalInventoryPackageDialogProps) {
  const { t } = useTranslation();
  const inputRef = useRef<HTMLInputElement>(null);
  const [file, setFile] = useState<File | null>(null);
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('SKIP');
  const [busy, setBusy] = useState<'preview' | 'confirm' | null>(null);
  const [uploadProgress, setUploadProgress] = useState<PackageUploadProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [selectedSupplierId, setSelectedSupplierId] = useState('');
  const [supplierValidationError, setSupplierValidationError] = useState('');
  const clientId = inventoryClientId?.trim() || undefined;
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
    setFile(null);
    setPreview(null);
    setConflictPolicy('SKIP');
    setBusy(null);
    setError(null);
    setSelectedSupplierId('');
    setSupplierValidationError('');
    if (inputRef.current) inputRef.current.value = '';
  }, [open]);

  useEffect(() => {
    if (!open) return;
    if (suppliers.length === 1) {
      setSelectedSupplierId(suppliers[0].id);
      return;
    }
    if (selectedSupplierId && !suppliers.some((supplier) => supplier.id === selectedSupplierId)) {
      setSelectedSupplierId('');
    }
  }, [open, selectedSupplierId, suppliers]);

  const handleClose = () => {
    if (busy) return;
    onClose();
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
    setError(null);
    setBusy('preview');
    try {
      if (isTxtImportFile(file)) {
        const result = await previewDinamicScannerTxtImport(inventoryId, file);
        setPreview({ kind: 'txt', data: result });
      } else {
        const result = await uploadLocalInventoryPackage(inventoryId, file, setUploadProgress);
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
        const result = await confirmDinamicScannerTxtImport(inventoryId, {
          export_id: preview.data.csv_import.export_id,
          conflict_policy: conflictPolicy,
          client_supplier_id: selectedSupplierId || undefined,
        });
        onSuccess?.({ kind: 'txt', data: result });
      } else {
        const result = await confirmLocalInventoryPackage(inventoryId, {
          export_id: preview.data.export_id,
          conflict_policy: conflictPolicy,
        });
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
  const exportId =
    preview?.kind === 'zip' ? preview.data.export_id : preview?.data.csv_import.export_id;
  const aisleId =
    preview?.kind === 'zip'
      ? preview.data.aisle_id
      : preview?.kind === 'txt'
        ? preview.data.aisle_id
        : null;
  const aisleLabel =
    preview?.kind === 'txt'
      ? preview.data.aisle_code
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
              disabled={!file || busy === 'preview'}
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
                  {preview.kind === 'txt' && preview.data.aisle_will_be_created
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
            {preview.kind === 'txt' && preview.data.aisle_will_be_created ? (
              <FormControl
                fullWidth
                size="small"
                sx={{ mb: 1.5 }}
                error={suppliersQuery.isError || Boolean(supplierValidationError)}
              >
                <InputLabel id="import-txt-supplier">
                  {t('inventory.import_package.supplier_label')}
                </InputLabel>
                <Select
                  labelId="import-txt-supplier"
                  label={t('inventory.import_package.supplier_label')}
                  value={selectedSupplierId}
                  onChange={(e) => {
                    setSelectedSupplierId(e.target.value);
                    setSupplierValidationError('');
                  }}
                  disabled={Boolean(busy) || suppliersQuery.isLoading || suppliersQuery.isError}
                >
                  <MenuItem value="" disabled>
                    {t('inventory.import_package.supplier_placeholder')}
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
