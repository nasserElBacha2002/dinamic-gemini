import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { I18nextProvider } from 'react-i18next';
import { describe, expect, it, vi } from 'vitest';
import i18n from '../src/i18n';
import RaspberryScannerDevicesModule from '../src/features/clients/components/RaspberryScannerDevicesModule';

vi.mock('../src/api/raspberryScannerDevicesApi', () => ({
  listRaspberryScannerDevices: vi.fn(async () => ({
    items: [
      {
        device_id: 'pi-1',
        client_id: 'client-a',
        display_name: 'Warehouse Pi',
        online: true,
        catalog: { packages: [] },
      },
    ],
  })),
}));

describe('RaspberryScannerDevicesModule', () => {
  it('renders device selector', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <I18nextProvider i18n={i18n}>
          <RaspberryScannerDevicesModule clientId="client-a" inventories={[]} />
        </I18nextProvider>
      </QueryClientProvider>
    );
    expect(await screen.findByLabelText(/Dispositivo|Device/i)).toBeInTheDocument();
  });
});