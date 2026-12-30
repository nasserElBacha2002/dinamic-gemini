import { V3_CLIENTS_BASE } from '../constants/v3ApiPaths';
import { apiRequestJson } from './request';
import type {
  ConfirmRemotePackageTransferRequest,
  CreateRemotePackageTransferRequest,
  LocalInventoryPackageResponse,
  RaspberryScannerDeviceListResponse,
  RemotePackageTransferResponse,
} from './types';

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? '';

function clientBase(clientId: string): string {
  return `${API_BASE}${V3_CLIENTS_BASE}/${encodeURIComponent(clientId)}`;
}

export interface RegisterRaspberryDeviceRequest {
  device_id: string;
  display_name: string;
}

export interface RegisterRaspberryDeviceResponse {
  device_id: string;
  client_id: string;
  display_name: string;
  device_token: string;
  created_at: string;
}

export async function registerRaspberryScannerDevice(
  clientId: string,
  body: RegisterRaspberryDeviceRequest,
  signal?: AbortSignal
): Promise<RegisterRaspberryDeviceResponse> {
  return apiRequestJson(`${clientBase(clientId)}/raspberry-devices`, {
    method: 'POST',
    body: JSON.stringify(body),
    signal,
  });
}

export async function revokeRaspberryScannerDevice(
  clientId: string,
  deviceId: string,
  signal?: AbortSignal
): Promise<void> {
  await apiRequestJson(
    `${clientBase(clientId)}/raspberry-devices/${encodeURIComponent(deviceId)}/revoke`,
    { method: 'POST', signal }
  );
}

export async function listRaspberryScannerDevices(
  clientId: string,
  signal?: AbortSignal
): Promise<RaspberryScannerDeviceListResponse> {
  return apiRequestJson(`${clientBase(clientId)}/raspberry-devices`, { signal });
}

export async function createRemotePackageTransfer(
  clientId: string,
  deviceId: string,
  body: CreateRemotePackageTransferRequest,
  signal?: AbortSignal
): Promise<RemotePackageTransferResponse> {
  return apiRequestJson(
    `${clientBase(clientId)}/raspberry-devices/${encodeURIComponent(deviceId)}/remote-package-transfers`,
    { method: 'POST', body: JSON.stringify(body), signal }
  );
}

export async function getRemotePackageTransfer(
  clientId: string,
  transferId: string,
  signal?: AbortSignal
): Promise<RemotePackageTransferResponse> {
  return apiRequestJson(
    `${clientBase(clientId)}/remote-package-transfers/${encodeURIComponent(transferId)}`,
    { signal }
  );
}

export async function getRemotePackageTransferPackagePreview(
  clientId: string,
  transferId: string,
  signal?: AbortSignal
): Promise<LocalInventoryPackageResponse> {
  return apiRequestJson(
    `${clientBase(clientId)}/remote-package-transfers/${encodeURIComponent(transferId)}/package-preview`,
    { signal }
  );
}

export async function confirmRemotePackageTransfer(
  clientId: string,
  transferId: string,
  body: ConfirmRemotePackageTransferRequest,
  signal?: AbortSignal
): Promise<LocalInventoryPackageResponse> {
  return apiRequestJson(
    `${clientBase(clientId)}/remote-package-transfers/${encodeURIComponent(transferId)}/confirm`,
    { method: 'POST', body: JSON.stringify(body), signal }
  );
}