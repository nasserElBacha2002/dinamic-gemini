/**
 * Local inventory ZIP package import (CSV + photos from mobile export).
 */

import { getStoredToken } from '../features/auth/storage';
import { V3_INVENTORIES_BASE } from '../constants/v3ApiPaths';
import { assertStoredPackageInventory } from './localInventoryPackageManifest';
import { apiRequestJson } from './request';
import { ApiError, type LocalInventoryPackageResponse } from './types';

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? '';

export type LocalInventoryPackageRequestScope = {
  /** Manifest client_id when the target inventory is provisional (not in Gemini yet). */
  provisionalClientId?: string;
};

/** Path prefix only (no query). */
export function localInventoryPackagesPath(inventoryId: string): string {
  return `${API_BASE}${V3_INVENTORIES_BASE}/${encodeURIComponent(inventoryId)}/local-inventory-packages`;
}

/** Append provisional_client_id after the full route path (never before `/uploads/...`). */
export function withProvisionalClientQuery(
  path: string,
  scope?: LocalInventoryPackageRequestScope
): string {
  const clientId = scope?.provisionalClientId?.trim();
  if (!clientId) return path;
  const separator = path.includes('?') ? '&' : '?';
  return `${path}${separator}provisional_client_id=${encodeURIComponent(clientId)}`;
}

/** POST …/local-inventory-packages/preview — multipart field `file`. */
export async function previewLocalInventoryPackage(
  inventoryId: string,
  file: File,
  signal?: AbortSignal,
  scope?: LocalInventoryPackageRequestScope
): Promise<LocalInventoryPackageResponse> {
  await assertStoredPackageInventory(file, inventoryId);
  const form = new FormData();
  form.append('file', file, file.name);
  const url = withProvisionalClientQuery(
    `${localInventoryPackagesPath(inventoryId)}/preview`,
    scope
  );
  return apiRequestJson<LocalInventoryPackageResponse>(url, {
    method: 'POST',
    body: form,
    signal,
  });
}

export interface PackageUploadProgress {
  block: number;
  totalBlocks: number;
  sentBytes: number;
  totalBytes: number;
  bytesPerSecond: number;
  attempt: number;
}

function uploadChunk(url: string, chunk: Blob, progress: (bytes: number) => void): Promise<void> {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('PUT', url);
    xhr.timeout = 120_000;
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    const token = getStoredToken();
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
    xhr.upload.onprogress = (event) => progress(event.loaded);
    const networkError = () => reject(new ApiError('Chunk upload interrupted'));
    xhr.onerror = networkError;
    xhr.ontimeout = networkError;
    xhr.onabort = networkError;
    xhr.onload = () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve();
        return;
      }
      let data;
      try {
        data = JSON.parse(xhr.responseText);
      } catch {
        data = undefined;
      }
      reject(new ApiError(data?.detail ?? xhr.statusText, xhr.status, data));
    };
    xhr.send(chunk);
  });
}

export async function uploadLocalInventoryPackage(
  inventoryId: string,
  file: File,
  onProgress: (progress: PackageUploadProgress) => void,
  scope?: LocalInventoryPackageRequestScope
): Promise<LocalInventoryPackageResponse> {
  await assertStoredPackageInventory(file, inventoryId);
  const uploadsRoot = `${localInventoryPackagesPath(inventoryId)}/uploads`;
  const hash = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
  const sha256 = Array.from(new Uint8Array(hash), (byte) =>
    byte.toString(16).padStart(2, '0'),
  ).join('');
  const { upload_id: uploadId, chunk_bytes: chunkBytes } = await apiRequestJson<{
    upload_id: string;
    chunk_bytes: number;
  }>(withProvisionalClientQuery(`${uploadsRoot}/init`, scope), {
    method: 'POST',
    body: { size_bytes: file.size, sha256, filename: file.name },
  });
  const uploadSessionPath = `${uploadsRoot}/${encodeURIComponent(uploadId)}`;
  const totalBlocks = Math.ceil(file.size / chunkBytes);
  for (let index = 0; index < totalBlocks; index++) {
    const start = index * chunkBytes;
    const chunk = file.slice(start, start + chunkBytes);
    for (let attempt = 1; ; attempt++) {
      const started = performance.now();
      const report = (bytes: number) => onProgress({
        block: index + 1,
        totalBlocks,
        sentBytes: start + bytes,
        totalBytes: file.size,
        bytesPerSecond: (bytes * 1000) / Math.max(1, performance.now() - started),
        attempt,
      });
      report(0);
      try {
        await uploadChunk(
          withProvisionalClientQuery(`${uploadSessionPath}/chunk/${index}`, scope),
          chunk,
          report
        );
        report(chunk.size);
        break;
      } catch (error) {
        if (!(error instanceof ApiError)) throw error;
        const retryable = !error.status || error.status >= 500 || error.status === 429 ||
          error.data?.code === 'PACKAGE_UPLOAD_BUSY';
        if (!retryable || attempt >= 3) throw error;
        await new Promise((resolve) => setTimeout(resolve, 500 * attempt));
      }
    }
  }
  return apiRequestJson<LocalInventoryPackageResponse>(
    withProvisionalClientQuery(`${uploadSessionPath}/complete`, scope),
    { method: 'POST' }
  );
}

/** POST …/local-inventory-packages/confirm */
export async function confirmLocalInventoryPackage(
  inventoryId: string,
  body: {
    export_id: string;
    conflict_policy?: 'SKIP' | 'REJECT';
    client_supplier_id?: string | null;
  },
  signal?: AbortSignal,
  scope?: LocalInventoryPackageRequestScope
): Promise<LocalInventoryPackageResponse> {
  const url = withProvisionalClientQuery(
    `${localInventoryPackagesPath(inventoryId)}/confirm`,
    scope
  );
  return apiRequestJson<LocalInventoryPackageResponse>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: {
      export_id: body.export_id,
      conflict_policy: body.conflict_policy ?? 'SKIP',
      ...(body.client_supplier_id !== undefined
        ? { client_supplier_id: body.client_supplier_id }
        : {}),
    },
    signal,
  });
}

/** GET …/local-inventory-packages/{package_id} */
export async function getLocalInventoryPackage(
  inventoryId: string,
  packageId: string,
  signal?: AbortSignal
): Promise<LocalInventoryPackageResponse> {
  return apiRequestJson<LocalInventoryPackageResponse>(
    `${localInventoryPackagesPath(inventoryId)}/${encodeURIComponent(packageId)}`,
    { method: 'GET', signal }
  );
}