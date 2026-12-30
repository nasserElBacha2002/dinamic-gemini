import { useEffect, useMemo, useState } from 'react';
import { useTranslation } from 'react-i18next';
import {
  Alert,
  Button,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  FormControl,
  InputLabel,
  MenuItem,
  Select,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { InventoryListItem } from '../../../api/types';
import {
  confirmRemotePackageTransfer,
  createRemotePackageTransfer,
  getRemotePackageTransfer,
  getRemotePackageTransferPackagePreview,
  listRaspberryScannerDevices,
  registerRaspberryScannerDevice,
  revokeRaspberryScannerDevice,
} from '../../../api/raspberryScannerDevicesApi';
import { queryKeys } from '../../../api/queryKeys';
import { ErrorAlert, LoadingBlock, SectionCard, StatusBadge } from '../../../components/ui';
import { formatDate } from '../../../utils/formatDate';
import { resolveApiErrorMessage } from '../../../utils/apiErrors';
import { useClientSuppliers } from '../../../hooks/useClients';

export interface RaspberryScannerDevicesModuleProps {
  clientId: string;
  inventories: InventoryListItem[];
}

type ConflictPolicy = 'SKIP' | 'REJECT';

type CatalogPackage = {
  capture_session_id?: string;
  export_id?: string;
  inventory_id?: string;
  upload_state?: string;
  zip_available?: boolean;
};

type CatalogInventoryRow = {
  id?: string;
  inventory_id?: string;
  name?: string;
  status?: string;
};

export default function RaspberryScannerDevicesModule({
  clientId,
  inventories,
}: RaspberryScannerDevicesModuleProps) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [selectedDeviceId, setSelectedDeviceId] = useState('');
  const [selectedPackageKey, setSelectedPackageKey] = useState('');
  const [targetInventoryId, setTargetInventoryId] = useState('');
  const [activeTransferId, setActiveTransferId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [registerOpen, setRegisterOpen] = useState(false);
  const [registerDeviceId, setRegisterDeviceId] = useState('');
  const [registerDisplayName, setRegisterDisplayName] = useState('');
  const [issuedToken, setIssuedToken] = useState<string | null>(null);
  const [conflictPolicy, setConflictPolicy] = useState<ConflictPolicy>('SKIP');
  const [selectedSupplierId, setSelectedSupplierId] = useState('');

  const devicesQuery = useQuery({
    queryKey: [...queryKeys.clients.detail(clientId), 'raspberry-devices'],
    queryFn: () => listRaspberryScannerDevices(clientId),
    enabled: Boolean(clientId),
    refetchInterval: activeTransferId ? 4000 : 15000,
  });

  const transferQuery = useQuery({
    queryKey: [...queryKeys.clients.detail(clientId), 'remote-transfer', activeTransferId ?? ''],
    queryFn: () => getRemotePackageTransfer(clientId, activeTransferId!),
    enabled: Boolean(activeTransferId),
    refetchInterval: 3000,
  });

  const transfer = transferQuery.data;

  const previewQuery = useQuery({
    queryKey: [
      ...queryKeys.clients.detail(clientId),
      'remote-transfer-preview',
      activeTransferId ?? '',
    ],
    queryFn: () => getRemotePackageTransferPackagePreview(clientId, activeTransferId!),
    enabled: Boolean(activeTransferId) && transfer?.status === 'preview_ready',
  });

  const selectedDevice = useMemo(
    () => (devicesQuery.data?.items ?? []).find((d) => d.device_id === selectedDeviceId),
    [devicesQuery.data?.items, selectedDeviceId]
  );

  const packageOptions = useMemo(() => {
    const raw = selectedDevice?.catalog?.packages;
    if (!Array.isArray(raw)) return [] as CatalogPackage[];
    return raw.filter((p): p is CatalogPackage => typeof p === 'object' && p !== null);
  }, [selectedDevice?.catalog?.packages]);

  const selectedPackage = useMemo(() => {
    return packageOptions.find(
      (p) => `${p.capture_session_id}:${p.export_id}` === selectedPackageKey
    );
  }, [packageOptions, selectedPackageKey]);

  const catalogInventoryById = useMemo(() => {
    const raw = selectedDevice?.catalog?.inventories;
    const map = new Map<string, CatalogInventoryRow>();
    if (!Array.isArray(raw)) return map;
    for (const row of raw) {
      if (typeof row !== 'object' || row === null) continue;
      const inv = row as CatalogInventoryRow;
      const id = String(inv.inventory_id ?? inv.id ?? '').trim();
      if (id) map.set(id, inv);
    }
    return map;
  }, [selectedDevice?.catalog?.inventories]);

  const formatSourceInventoryLabel = (inventoryId?: string | null) => {
    const id = (inventoryId ?? '').trim();
    if (!id) return t('common.notAvailable');
    const row = catalogInventoryById.get(id);
    if (row?.status === 'local_provisional') {
      return t('raspberryScanner.provisionalInventory', { id, name: row.name ?? id });
    }
    return row?.name ? `${row.name} (${id})` : id;
  };

  const requestMutation = useMutation({
    mutationFn: async () => {
      if (!selectedDevice || !selectedPackage?.capture_session_id || !selectedPackage.export_id) {
        throw new Error(t('raspberryScanner.remoteImport.missingSelection'));
      }
      if (!targetInventoryId) {
        throw new Error(t('raspberryScanner.remoteImport.missingInventory'));
      }
      const idempotencyKey = `web-${selectedDevice.device_id}-${selectedPackage.export_id}-${targetInventoryId}`;
      return createRemotePackageTransfer(clientId, selectedDevice.device_id, {
        target_inventory_id: targetInventoryId,
        source_capture_session_id: selectedPackage.capture_session_id,
        source_export_id: selectedPackage.export_id,
        source_inventory_id: selectedPackage.inventory_id ?? null,
        idempotency_key: idempotencyKey,
      });
    },
    onSuccess: (data) => {
      setActiveTransferId(data.transfer_id);
      setError(null);
    },
    onError: (err) => setError(resolveApiErrorMessage(err, 'raspberryScanner.remoteImport.requestError')),
  });

  const registerMutation = useMutation({
    mutationFn: () =>
      registerRaspberryScannerDevice(clientId, {
        device_id: registerDeviceId.trim(),
        display_name: registerDisplayName.trim() || registerDeviceId.trim(),
      }),
    onSuccess: async (data) => {
      setIssuedToken(data.device_token);
      setRegisterOpen(false);
      setRegisterDeviceId('');
      setRegisterDisplayName('');
      setError(null);
      await queryClient.invalidateQueries({
        queryKey: [...queryKeys.clients.detail(clientId), 'raspberry-devices'],
      });
    },
    onError: (err) => setError(resolveApiErrorMessage(err, 'errors.request_failed')),
  });

  const revokeMutation = useMutation({
    mutationFn: () => revokeRaspberryScannerDevice(clientId, selectedDeviceId),
    onSuccess: async () => {
      setSelectedDeviceId('');
      setSelectedPackageKey('');
      setActiveTransferId(null);
      setError(null);
      await queryClient.invalidateQueries({
        queryKey: [...queryKeys.clients.detail(clientId), 'raspberry-devices'],
      });
    },
    onError: (err) => setError(resolveApiErrorMessage(err, 'errors.request_failed')),
  });

  const suppliersQuery = useClientSuppliers(
    clientId,
    { page: 1, page_size: 200 },
    { enabled: Boolean(clientId) && transfer?.status === 'preview_ready' }
  );
  const suppliers = useMemo(
    () => suppliersQuery.data?.items ?? [],
    [suppliersQuery.data?.items]
  );
  const zipFreeAisleCapture =
    Boolean(previewQuery.data?.aisle_will_be_created) &&
    !previewQuery.data?.manifest_client_supplier_id?.trim();

  useEffect(() => {
    if (!zipFreeAisleCapture && suppliers.length === 1) {
      setSelectedSupplierId(suppliers[0].id);
    }
    const fromManifest = previewQuery.data?.manifest_client_supplier_id?.trim();
    if (fromManifest && suppliers.some((s) => s.id === fromManifest)) {
      setSelectedSupplierId(fromManifest);
    }
  }, [previewQuery.data, suppliers, zipFreeAisleCapture]);

  const confirmMutation = useMutation({
    mutationFn: () => {
      const aislePending = Boolean(previewQuery.data?.aisle_will_be_created);
      const supplierId = aislePending
        ? selectedSupplierId.trim() ||
          previewQuery.data?.manifest_client_supplier_id?.trim() ||
          ''
        : '';
      return confirmRemotePackageTransfer(clientId, activeTransferId!, {
        conflict_policy: conflictPolicy,
        ...(aislePending ? { client_supplier_id: supplierId || null } : {}),
      });
    },
    onSuccess: async () => {
      setError(null);
      await queryClient.invalidateQueries({ queryKey: queryKeys.clients.detail(clientId) });
    },
    onError: (err) =>
      setError(
        resolveApiErrorMessage(err, 'inventory.import_package.confirm_error')
      ),
  });

  const provisionalSourceInventoryId = selectedPackage?.inventory_id?.trim() ?? '';
  const isProvisionalPackage =
    Boolean(provisionalSourceInventoryId) &&
    !inventories.some((inv) => inv.id === provisionalSourceInventoryId);

  const previewCsv = previewQuery.data?.csv_import;
  const previewRejectedSample =
    previewCsv?.rows?.filter((row) => row.status === 'REJECTED').slice(0, 5) ?? [];
  const packageInventoryId = selectedPackage?.inventory_id?.trim() ?? '';
  const targetMatchesPackage =
    !packageInventoryId || targetInventoryId.trim() === packageInventoryId;
  const previewLoadedOk =
    previewQuery.isSuccess && previewQuery.data != null && previewCsv != null;
  const confirmBlockedByPreview =
    transfer?.status !== 'preview_ready' ||
    previewQuery.isLoading ||
    previewQuery.isError ||
    !previewLoadedOk ||
    !targetMatchesPackage ||
    (conflictPolicy === 'REJECT' && (previewCsv?.rejected_rows ?? 0) > 0);

  return (
    <SectionCard title={t('raspberryScanner.title')}>
      {devicesQuery.isLoading ? <LoadingBlock /> : null}
      {devicesQuery.isError ? <ErrorAlert error={devicesQuery.error} /> : null}
      {!devicesQuery.isLoading && !devicesQuery.isError ? (
        <Stack spacing={2}>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <Button variant="outlined" onClick={() => setRegisterOpen(true)}>
              {t('raspberryScanner.registerDevice')}
            </Button>
            {selectedDeviceId ? (
              <Button
                variant="outlined"
                color="error"
                disabled={revokeMutation.isPending}
                onClick={() => revokeMutation.mutate()}
              >
                {t('raspberryScanner.revokeDevice')}
              </Button>
            ) : null}
          </Stack>

          <FormControl fullWidth size="small">
            <InputLabel id="raspberry-device-label">{t('raspberryScanner.device')}</InputLabel>
            <Select
              labelId="raspberry-device-label"
              label={t('raspberryScanner.device')}
              value={selectedDeviceId}
              onChange={(e) => {
                setSelectedDeviceId(e.target.value);
                setSelectedPackageKey('');
                setTargetInventoryId('');
                setActiveTransferId(null);
              }}
            >
              {(devicesQuery.data?.items ?? []).map((device) => (
                <MenuItem key={device.device_id} value={device.device_id}>
                  <Stack direction="row" spacing={1} alignItems="center">
                    <span>{device.display_name}</span>
                    <StatusBadge
                      label={
                        device.online
                          ? t('raspberryScanner.online')
                          : t('raspberryScanner.offline')
                      }
                      semantic={device.online ? 'success' : 'neutral'}
                    />
                  </Stack>
                </MenuItem>
              ))}
            </Select>
          </FormControl>

          {selectedDevice ? (
            <Typography variant="body2" color="text.secondary">
              {t('raspberryScanner.lastHeartbeat')}:{' '}
              {formatDate(selectedDevice.last_heartbeat_at) || t('common.notAvailable')}
            </Typography>
          ) : null}

          {selectedDeviceId ? (
            <FormControl fullWidth size="small">
              <InputLabel id="raspberry-package-label">
                {t('raspberryScanner.package')}
              </InputLabel>
              <Select
                labelId="raspberry-package-label"
                label={t('raspberryScanner.package')}
                value={selectedPackageKey}
                onChange={(e) => {
                  setSelectedPackageKey(e.target.value);
                  setActiveTransferId(null);
                  const pkg = packageOptions.find(
                    (p) => `${p.capture_session_id}:${p.export_id}` === e.target.value
                  );
                  const pkgInvId = pkg?.inventory_id?.trim() ?? '';
                  if (
                    pkgInvId &&
                    !inventories.some((inv) => inv.id === pkgInvId) &&
                    catalogInventoryById.get(pkgInvId)?.status === 'local_provisional'
                  ) {
                    setTargetInventoryId(pkgInvId);
                  } else if (pkgInvId && inventories.some((inv) => inv.id === pkgInvId)) {
                    setTargetInventoryId(pkgInvId);
                  } else {
                    setTargetInventoryId('');
                  }
                }}
              >
                {packageOptions.map((pkg) => {
                  const key = `${pkg.capture_session_id}:${pkg.export_id}`;
                  return (
                    <MenuItem key={key} value={key} disabled={!pkg.zip_available}>
                      {pkg.export_id} · {formatSourceInventoryLabel(pkg.inventory_id)} ({pkg.upload_state})
                    </MenuItem>
                  );
                })}
              </Select>
            </FormControl>
          ) : null}

          <FormControl fullWidth size="small">
            <InputLabel id="target-inventory-label">
              {t('raspberryScanner.targetInventory')}
            </InputLabel>
            <Select
              labelId="target-inventory-label"
              label={t('raspberryScanner.targetInventory')}
              value={targetInventoryId}
              onChange={(e) => setTargetInventoryId(e.target.value)}
            >
              {isProvisionalPackage ? (
                <MenuItem value={provisionalSourceInventoryId}>
                  {t('raspberryScanner.createInventoryFromPackage', {
                    label: formatSourceInventoryLabel(provisionalSourceInventoryId),
                  })}
                </MenuItem>
              ) : null}
              {inventories
                .filter((inv) => !packageInventoryId || inv.id === packageInventoryId)
                .map((inv) => (
                  <MenuItem key={inv.id} value={inv.id}>
                    {inv.name}
                  </MenuItem>
                ))}
            </Select>
          </FormControl>

          {isProvisionalPackage ? (
            <Alert severity="info">
              {t('raspberryScanner.remoteImport.provisionalInventory', {
                inventoryId: provisionalSourceInventoryId,
              })}
            </Alert>
          ) : null}

          {transfer?.status === 'preview_ready' ? (
            <FormControl fullWidth size="small">
              <InputLabel id="remote-conflict-policy-label">
                {t('inventory.import_package.conflict_policy')}
              </InputLabel>
              <Select
                labelId="remote-conflict-policy-label"
                label={t('inventory.import_package.conflict_policy')}
                value={conflictPolicy}
                onChange={(e) => setConflictPolicy(e.target.value as ConflictPolicy)}
              >
                <MenuItem value="SKIP">{t('inventory.import_package.conflict_skip')}</MenuItem>
                <MenuItem value="REJECT">{t('inventory.import_package.conflict_reject')}</MenuItem>
              </Select>
            </FormControl>
          ) : null}

          {transfer?.status === 'preview_ready' && previewQuery.data?.aisle_will_be_created ? (
            <FormControl fullWidth size="small" disabled={zipFreeAisleCapture}>
              <InputLabel id="remote-supplier-label">
                {t('inventory.import_package.supplier_label')}
              </InputLabel>
              <Select
                labelId="remote-supplier-label"
                label={t('inventory.import_package.supplier_label')}
                value={zipFreeAisleCapture ? '' : selectedSupplierId}
                onChange={(e) => setSelectedSupplierId(e.target.value)}
              >
                {zipFreeAisleCapture ? (
                  <MenuItem value="">
                    {t('inventory.import_package.supplier_none_free_capture')}
                  </MenuItem>
                ) : (
                  suppliers.map((supplier) => (
                    <MenuItem key={supplier.id} value={supplier.id}>
                      {supplier.name}
                    </MenuItem>
                  ))
                )}
              </Select>
            </FormControl>
          ) : null}

          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <Button
              variant="contained"
              disabled={requestMutation.isPending}
              onClick={() => requestMutation.mutate()}
            >
              {t('raspberryScanner.requestImport')}
            </Button>
            {transfer?.status === 'preview_ready' ? (
              <Button
                variant="outlined"
                color="primary"
                disabled={
                  confirmMutation.isPending ||
                  previewQuery.isLoading ||
                  confirmBlockedByPreview
                }
                onClick={() => confirmMutation.mutate()}
              >
                {t('raspberryScanner.confirmImport')}
              </Button>
            ) : null}
          </Stack>

          {previewQuery.isLoading ? <LoadingBlock /> : null}
          {previewCsv ? (
            <Stack spacing={1} data-testid="remote-import-preview-summary">
              <Alert severity={confirmBlockedByPreview ? 'warning' : 'info'}>
                {t('inventory.import_package.preview_ready', {
                  exportId: previewQuery.data?.export_id ?? '',
                  valid: previewCsv.valid_rows,
                  total: previewCsv.total_rows,
                  rejected: previewCsv.rejected_rows,
                  photos: previewQuery.data?.included_photo_count ?? 0,
                })}
              </Alert>
              {previewRejectedSample.length > 0 ? (
                <Typography variant="body2" color="text.secondary">
                  {t('inventory.import_package.rejected_hint')}
                  {previewRejectedSample.map((row) => (
                    <span key={`${row.row_number}-${row.status}`}>
                      {' '}
                      · {row.validation_errors[0] ?? row.status}
                    </span>
                  ))}
                </Typography>
              ) : null}
            </Stack>
          ) : null}
          {previewQuery.isError ? (
            <ErrorAlert error={previewQuery.error} />
          ) : null}

          {transfer ? (
            <Alert severity={transfer.status === 'failed' ? 'error' : 'info'}>
              {t('raspberryScanner.transferStatus', { status: transfer.status })}
              {transfer.server_export_id
                ? ` · ${t('raspberryScanner.serverExportId')}: ${transfer.server_export_id}`
                : ''}
              {transfer.error_message ? ` — ${transfer.error_message}` : ''}
            </Alert>
          ) : null}

          {issuedToken ? (
            <Alert severity="warning" onClose={() => setIssuedToken(null)}>
              {t('raspberryScanner.deviceTokenOnce', { token: issuedToken })}
            </Alert>
          ) : null}

          {error ? <Alert severity="error">{error}</Alert> : null}
        </Stack>
      ) : null}

      <Dialog open={registerOpen} onClose={() => setRegisterOpen(false)} maxWidth="sm" fullWidth>
        <DialogTitle>{t('raspberryScanner.registerDevice')}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ pt: 1 }}>
            <TextField
              label={t('raspberryScanner.register.deviceId')}
              value={registerDeviceId}
              onChange={(e) => setRegisterDeviceId(e.target.value)}
              fullWidth
              size="small"
            />
            <TextField
              label={t('raspberryScanner.register.displayName')}
              value={registerDisplayName}
              onChange={(e) => setRegisterDisplayName(e.target.value)}
              fullWidth
              size="small"
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={() => setRegisterOpen(false)}>{t('common.cancel')}</Button>
          <Button
            variant="contained"
            disabled={registerMutation.isPending || !registerDeviceId.trim()}
            onClick={() => registerMutation.mutate()}
          >
            {t('common.save')}
          </Button>
        </DialogActions>
      </Dialog>
    </SectionCard>
  );
}