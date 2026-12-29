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