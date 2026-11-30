/**
 * Physical product label mint API (D1).
 */

import { V3_CLIENTS_BASE } from '../constants/v3ApiPaths';
import { apiRequestJson } from './request';

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? '';

export interface IssuedProductLabel {
  label_id: string;
  internal_code: string;
  quantity: number;
  format_version: string;
  checksum: string;
  payload: string;
  created_at: string;
}

export interface IssueProductLabelsRequest {
  internal_code: string;
  quantity: number;
  count?: number;
}

export interface IssueProductLabelsResponse {
  items: IssuedProductLabel[];
}

export interface IssueProductLabelsOptions {
  /** Durable replay key — same key + payload returns the original mint result. */
  idempotencyKey?: string;
}

const LABEL_PORTAL_BASE = `${API_BASE}/api/v3/label-portal`;

export async function issuePortalProductLabels(
  body: IssueProductLabelsRequest,
  options?: IssueProductLabelsOptions
): Promise<IssueProductLabelsResponse> {
  const headers: Record<string, string> = {};
  const idem = (options?.idempotencyKey ?? '').trim();
  if (idem) {
    headers['Idempotency-Key'] = idem;
  }
  return apiRequestJson<IssueProductLabelsResponse>(`${LABEL_PORTAL_BASE}/product-labels`, {
    method: 'POST',
    headers,
    body: {
      internal_code: body.internal_code,
      quantity: body.quantity,
      count: body.count ?? 1,
    },
  });
}

export async function issueProductLabels(
  clientId: string,
  body: IssueProductLabelsRequest,
  options?: IssueProductLabelsOptions
): Promise<IssueProductLabelsResponse> {
  const headers: Record<string, string> = {};
  const idem = (options?.idempotencyKey ?? '').trim();
  if (idem) {
    headers['Idempotency-Key'] = idem;
  }
  // Pass a plain object: apiRequestJson stringifies and sets Content-Type.
  // Pre-stringifying skips Content-Type and FastAPI returns 422 on the body.
  return apiRequestJson<IssueProductLabelsResponse>(
    `${API_BASE}${V3_CLIENTS_BASE}/${encodeURIComponent(clientId)}/product-labels`,
    {
      method: 'POST',
      headers,
      body: {
        internal_code: body.internal_code,
        quantity: body.quantity,
        count: body.count ?? 1,
      },
    }
  );
}
