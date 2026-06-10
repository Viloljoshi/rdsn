import React from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom';

// ── Mocks ──────────────────────────────────────────────────────────────────
const mockApiFetch = jest.fn();

jest.mock('@/lib/api-client', () => ({
  apiFetch: (...args: unknown[]) => mockApiFetch(...args),
  fetcher: jest.fn(),
}));

jest.mock('@/contexts/auth-context', () => ({
  useAuth: () => ({ logout: jest.fn() }),
}));

jest.mock('next/navigation', () => ({
  useRouter: () => ({ replace: jest.fn() }),
}));

// useSWR is called once for /config/webhook-url and once for /config/auto-send.
// Branch on the key so the auto-send card renders in custom_pacs mode.
jest.mock('swr', () => ({
  __esModule: true,
  default: (key: string) => {
    if (key === '/config/auto-send') {
      return {
        data: {
          mode: 'custom_pacs',
          protocol: 'cstore',
          destination_ae: 'PACS',
          destination_host: 'pacs.example.com',
          destination_port: '11112',
          destination_url: '',
        },
        error: undefined,
        isLoading: false,
        mutate: jest.fn(),
      };
    }
    return { data: { webhook_url: '' }, error: undefined, isLoading: false, mutate: jest.fn() };
  },
}));

import SettingsPage from '@/app/(protected)/settings/page';

describe('Settings auto-send protocol selection', () => {
  beforeEach(() => mockApiFetch.mockReset());

  it('shows the protocol selector and C-STORE fields by default', () => {
    render(<SettingsPage />);
    expect(screen.getByTestId('auto-send-protocol')).toHaveValue('cstore');
    expect(screen.getByTestId('auto-send-ae')).toBeInTheDocument();
    expect(screen.getByTestId('auto-send-host')).toBeInTheDocument();
    expect(screen.getByTestId('auto-send-port')).toBeInTheDocument();
    expect(screen.queryByTestId('auto-send-url')).not.toBeInTheDocument();
  });

  it('switching to DICOMweb shows the STOW-RS URL field and hides C-STORE fields', () => {
    render(<SettingsPage />);
    fireEvent.change(screen.getByTestId('auto-send-protocol'), { target: { value: 'dicomweb' } });
    expect(screen.getByTestId('auto-send-url')).toBeInTheDocument();
    expect(screen.queryByTestId('auto-send-ae')).not.toBeInTheDocument();
    expect(screen.queryByTestId('auto-send-host')).not.toBeInTheDocument();
  });

  it('saves a dicomweb auto-send config with protocol and destination_url', async () => {
    mockApiFetch.mockResolvedValue({ ok: true, json: async () => ({}) });
    render(<SettingsPage />);
    fireEvent.change(screen.getByTestId('auto-send-protocol'), { target: { value: 'dicomweb' } });
    fireEvent.change(screen.getByTestId('auto-send-url'), {
      target: { value: 'https://pacs.example.com/dicomweb' },
    });
    fireEvent.click(screen.getByText('Save Configuration'));

    expect(mockApiFetch).toHaveBeenCalledWith(
      '/config/auto-send',
      expect.objectContaining({ method: 'PATCH' }),
    );
    const body = JSON.parse(mockApiFetch.mock.calls[0][1].body);
    expect(body.protocol).toBe('dicomweb');
    expect(body.destination_url).toBe('https://pacs.example.com/dicomweb');
  });
});
