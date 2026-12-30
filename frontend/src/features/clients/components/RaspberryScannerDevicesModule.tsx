import { useMemo, useState } from 'react';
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
  listRaspberryScannerDevices,
  registerRaspberryScannerDevice,
  revokeRaspberryScannerDevice,
} from '../../../api/raspberryScannerDevicesApi';
import { queryKeys } from '../../../api/queryKeys';
import { ErrorAlert, LoadingBlock, SectionCard, StatusBadge } from '../../../components/ui';
import { formatDate } from '../../../utils/formatDate';
import { resolveApiErrorMessage } from '../../../utils/apiErrors';

export interface RaspberryScannerDevicesModuleProps {
  clientId: string;
  inventories: InventoryListItem[];
}

type CatalogPackage = {
  capture_session_id?: string;
  export_id?: string;
  inventory_id?: string;
  upload_state?: string;
  zip_available?: boolean;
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

  const confirmMutation = useMutation({
    mutationFn: () => confirmRemotePackageTransfer(clientId, activeTransferId!, { conflict_policy: 'SKIP' }),
    onSuccess: async () => {
      setError(null);
      await queryClient.invalidateQueries({ queryKey: queryKeys.clients.detail(clientId) });
    },
    onError: (err) => setError(resolveApiErrorMessage(err, 'raspberryScanner.remoteImport.confirmError')),
  });

  const transfer = transferQuery.data;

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
                onChange={(e) => setSelectedPackageKey(e.target.value)}
              >
                {packageOptions.map((pkg) => {
                  const key = `${pkg.capture_session_id}:${pkg.export_id}`;
                  return (
                    <MenuItem key={key} value={key} disabled={!pkg.zip_available}>
                      {pkg.export_id} · {pkg.inventory_id} ({pkg.upload_state})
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
              {inventories.map((inv) => (
                <MenuItem key={inv.id} value={inv.id}>
                  {inv.name}
                </MenuItem>
              ))}
            </Select>
          </FormControl>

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
                disabled={confirmMutation.isPending}
                onClick={() => confirmMutation.mutate()}
              >
                {t('raspberryScanner.confirmImport')}
              </Button>
            ) : null}
          </Stack>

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