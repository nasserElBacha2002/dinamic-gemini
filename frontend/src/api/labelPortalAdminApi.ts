import { apiRequestJson } from './request';

const API_BASE: string = import.meta.env.VITE_API_BASE_URL ?? '';
const ADMIN_BASE = `${API_BASE}/api/v3/admin/label-portal`;

export interface LabelPortalAccount {
  id: string;
  name: string;
  is_active: boolean;
}

export interface LabelPortalUser {
  id: string;
  account_id: string;
  username: string;
  full_name: string | null;
  is_active: boolean;
}

export interface LabelPortalDirectory {
  accounts: LabelPortalAccount[];
  users: LabelPortalUser[];
}

export async function fetchLabelPortalDirectory(): Promise<LabelPortalDirectory> {
  return apiRequestJson<LabelPortalDirectory>(`${ADMIN_BASE}/directory`);
}

export async function createLabelPortalAccount(name: string): Promise<LabelPortalAccount> {
  return apiRequestJson<LabelPortalAccount>(`${ADMIN_BASE}/accounts`, {
    method: 'POST',
    body: { name },
  });
}

export async function createLabelPortalUser(payload: {
  account_id: string;
  username: string;
  password: string;
  full_name?: string | null;
}): Promise<LabelPortalUser> {
  return apiRequestJson<LabelPortalUser>(`${ADMIN_BASE}/users`, {
    method: 'POST',
    body: payload,
  });
}

export async function updateLabelPortalUser(
  userId: string,
  payload: { full_name?: string | null; is_active?: boolean; new_password?: string | null }
): Promise<LabelPortalUser> {
  return apiRequestJson<LabelPortalUser>(`${ADMIN_BASE}/users/${encodeURIComponent(userId)}`, {
    method: 'PATCH',
    body: payload,
  });
}