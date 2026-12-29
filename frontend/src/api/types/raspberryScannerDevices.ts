export type RemotePackageTransferStatus =
  | 'pending'
  | 'transferring'
  | 'received'
  | 'preview_ready'
  | 'confirmed'
  | 'failed';

export interface RaspberryScannerDeviceListItem {
  device_id: string;
  client_id: string;
  display_name: string;
  revoked_at?: string | null;
  last_heartbeat_at?: string | null;
  software_version?: string | null;
  online: boolean;
  catalog?: {
    inventories?: Array<Record<string, string | null>>;
    packages?: Array<Record<string, unknown>>;
  } | null;
}

export interface RaspberryScannerDeviceListResponse {
  items: RaspberryScannerDeviceListItem[];
}

export interface CreateRemotePackageTransferRequest {
  target_inventory_id: string;
  source_capture_session_id: string;
  source_export_id: string;
  source_inventory_id?: string | null;
  idempotency_key: string;
}

export interface RemotePackageTransferResponse {
  transfer_id: string;
  client_id: string;
  device_id: string;
  target_inventory_id: string;
  source_capture_session_id: string;
  source_export_id: string;
  source_inventory_id?: string | null;
  status: RemotePackageTransferStatus;
  package_id?: string | null;
  server_export_id?: string | null;
  error_code?: string | null;
  error_message?: string | null;
  expires_at: string;
  created_at: string;
  updated_at: string;
  duplicate?: boolean;
}

export interface ConfirmRemotePackageTransferRequest {
  conflict_policy?: string;
  client_supplier_id?: string | null;
}