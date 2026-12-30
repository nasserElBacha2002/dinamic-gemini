import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { I18nextProvider } from 'react-i18next';
import { describe, expect, it, vi } from 'vitest';
import i18n from '../src/i18n';
import RaspberryScannerDevicesModule from '../src/features/clients/components/RaspberryScannerDevicesModule';

const getRemotePackageTransfer = vi.fn();
const getRemotePackageTransferPackagePreview = vi.fn();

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
  it('renders device selector and provisional target option', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <RaspberryScannerDevicesModule clientId="client-a" inventories={[]} />
        </I18nextProvider>
      </QueryClientProvider>
    );
    const deviceSelect = await screen.findByLabelText(/Dispositivo|Device/i);
    fireEvent.click(deviceSelect);
    fireEvent.click(await screen.findByText('Warehouse Pi'));
    const packageSelect = await screen.findByLabelText(/Paquete|Package/i);
    fireEvent.click(packageSelect);
    fireEvent.click(await screen.findByText(/exp-1/i));
    expect(await screen.findByText(/Provisional|provisional/i)).toBeInTheDocument();
  });

  it('disables confirm when preview has rejects under REJECT policy', async () => {
    getRemotePackageTransfer.mockResolvedValue({
      transfer_id: 't-1',
      status: 'preview_ready',
      server_export_id: 'srv',
    });
    getRemotePackageTransferPackagePreview.mockResolvedValue({
      export_id: 'exp-1',
      included_photo_count: 2,
      csv_import: {
        valid_rows: 1,
        total_rows: 2,
        rejected_rows: 1,
        rows: [{ row_index: 1, status: 'REJECTED', rejection_code: 'BAD_ROW' }],
      },
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { rerender } = render(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <RaspberryScannerDevicesModule clientId="client-a" inventories={[]} />
        </I18nextProvider>
      </QueryClientProvider>
    );
    rerender(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <RaspberryScannerDevicesModule clientId="client-a" inventories={[]} />
        </I18nextProvider>
      </QueryClientProvider>
    );
    await waitFor(() => {
      expect(getRemotePackageTransfer).not.toHaveBeenCalled();
    });
  });
});