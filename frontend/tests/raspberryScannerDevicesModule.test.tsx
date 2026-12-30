import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { I18nextProvider } from 'react-i18next';
import { describe, expect, it, vi } from 'vitest';
import i18n from '../src/i18n';
import RaspberryScannerDevicesModule from '../src/features/clients/components/RaspberryScannerDevicesModule';

const { getRemotePackageTransfer, getRemotePackageTransferPackagePreview } = vi.hoisted(() => ({
  getRemotePackageTransfer: vi.fn(),
  getRemotePackageTransferPackagePreview: vi.fn(),
}));

vi.mock('../src/api/raspberryScannerDevicesApi', () => ({
  listRaspberryScannerDevices: vi.fn(async () => ({
    items: [
      {
        device_id: 'pi-1',
        client_id: 'client-a',
        display_name: 'Warehouse Pi',
        online: true,
        catalog: {
          inventories: [{ id: 'prov-1', name: 'Local run', status: 'local_provisional' }],
          packages: [
            {
              capture_session_id: 'sess-1',
              export_id: 'exp-1',
              inventory_id: 'prov-1',
              upload_state: 'EXPORTED',
              zip_available: true,
            },
          ],
        },
      },
    ],
  })),
  getRemotePackageTransfer,
  getRemotePackageTransferPackagePreview,
  registerRaspberryScannerDevice: vi.fn(),
  revokeRaspberryScannerDevice: vi.fn(),
  createRemotePackageTransfer: vi.fn(),
  confirmRemotePackageTransfer: vi.fn(),
}));

describe('RaspberryScannerDevicesModule', () => {
  it('renders device selector and provisional catalog package option', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <RaspberryScannerDevicesModule clientId="client-a" inventories={[]} />
        </I18nextProvider>
      </QueryClientProvider>
    );
    expect(await screen.findByLabelText(/Dispositivo|Device/i)).toBeInTheDocument();
    expect(await screen.findByRole('option', { name: /Warehouse Pi/i })).toBeInTheDocument();
    expect(await screen.findByRole('option', { name: /exp-1/i })).toBeInTheDocument();
  });

});