import '@testing-library/jest-dom/vitest';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import LabelsPortalPage from '../src/pages/LabelsPortalPage';

const { mockUseAuth } = vi.hoisted(() => ({
  mockUseAuth: vi.fn(),
}));

vi.mock('../src/features/auth', () => ({
  useAuth: () => mockUseAuth(),
}));

vi.mock('../src/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../src/hooks')>();
  return {
    ...actual,
    useClients: () => ({
      data: { items: [{ id: 'c1', name: 'Cliente Uno', status: 'active' }] },
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    }),
    useClient: () => ({
      data: { id: 'c1', name: 'Cliente Uno', status: 'active' },
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    }),
    useClientSuppliers: () => ({
      data: { items: [] },
      isLoading: false,
      isError: false,
      error: null,
      refetch: vi.fn(),
    }),
  };
});

function renderPortal() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={['/etiquetas']}>
        <LabelsPortalPage />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

describe('LabelsPortalPage', () => {
  it('renders portal title for authorized platform user', () => {
    mockUseAuth.mockReturnValue({
      user: { id: 'admin', username: 'admin', role: 'platform_admin' },
      token: 't',
      initialized: true,
      logout: vi.fn(),
    });
    renderPortal();
    expect(screen.getByRole('heading', { name: /generador de etiquetas/i })).toBeInTheDocument();
  });

  it('shows forbidden message when user lacks capability', () => {
    mockUseAuth.mockReturnValue({
      user: { id: 'r1', username: 'reader', role: 'reader' },
      token: 't',
      initialized: true,
      logout: vi.fn(),
    });
    renderPortal();
    expect(screen.getByText(/no tenés permiso/i)).toBeInTheDocument();
  });
});