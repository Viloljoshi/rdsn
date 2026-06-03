import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { DestinationForm } from '@/components/DestinationForm';

function noop() { return Promise.resolve(); }
const onCancel = jest.fn();

describe('DestinationForm', () => {
  beforeEach(() => {
    onCancel.mockClear();
  });

  // ── Basic rendering ─────────────────────────────────────────────────────────

  it('renders the form', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('destination-form')).toBeInTheDocument();
  });

  it('renders Name and Protocol fields', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-name')).toBeInTheDocument();
    expect(screen.getByTestId('dest-protocol')).toBeInTheDocument();
  });

  it('renders result config fields for all protocols', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-return-method')).toBeInTheDocument();
    expect(screen.getByTestId('dest-result-format')).toBeInTheDocument();
    expect(screen.getByTestId('dest-result-timeout')).toBeInTheDocument();
  });

  it('renders TLS toggle', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-tls-toggle')).toBeInTheDocument();
  });

  it('renders active toggle', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-active-toggle')).toBeInTheDocument();
  });

  it('renders with custom submitLabel', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} submitLabel="Update" />);
    expect(screen.getByText('Update')).toBeInTheDocument();
  });

  it('calls onCancel when Cancel is clicked', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByText('Cancel'));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  // ── Protocol switching — cstore ─────────────────────────────────────────────

  it('selecting cstore shows ae_title, host, port; hides endpoint_url and auth fields', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'cstore' } });

    expect(screen.getByTestId('dest-ae-title')).toBeInTheDocument();
    expect(screen.getByTestId('dest-host')).toBeInTheDocument();
    expect(screen.getByTestId('dest-port')).toBeInTheDocument();

    expect(screen.queryByTestId('dest-endpoint')).toBeNull();
    expect(screen.queryByTestId('dest-auth-type')).toBeNull();
  });

  it('selecting dicomweb shows endpoint_url and auth; hides cstore fields', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    // default is dicomweb — confirm
    expect(screen.getByTestId('dest-endpoint')).toBeInTheDocument();
    expect(screen.getByTestId('dest-auth-type')).toBeInTheDocument();

    expect(screen.queryByTestId('dest-ae-title')).toBeNull();
    expect(screen.queryByTestId('dest-host')).toBeNull();
    expect(screen.queryByTestId('dest-port')).toBeNull();
  });

  it('selecting rest shows endpoint_url and auth; hides cstore fields', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'rest' } });

    expect(screen.getByTestId('dest-endpoint')).toBeInTheDocument();
    expect(screen.getByTestId('dest-auth-type')).toBeInTheDocument();

    expect(screen.queryByTestId('dest-ae-title')).toBeNull();
    expect(screen.queryByTestId('dest-host')).toBeNull();
    expect(screen.queryByTestId('dest-port')).toBeNull();
  });

  // ── Auth credential fields (dicomweb / rest) ─────────────────────────────────

  it('shows API key field when auth type is api_key', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-auth-type'), { target: { value: 'api_key' } });
    expect(screen.getByTestId('dest-api-key')).toBeInTheDocument();
  });

  it('shows bearer token field when auth type is bearer_token', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-auth-type'), { target: { value: 'bearer_token' } });
    expect(screen.getByTestId('dest-bearer-token')).toBeInTheDocument();
  });

  it('does not show credential field when auth type is none', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.queryByTestId('dest-api-key')).toBeNull();
    expect(screen.queryByTestId('dest-bearer-token')).toBeNull();
  });

  // ── Webhook secret conditional ─────────────────────────────────────────────

  it('webhook_secret field appears only when return_method is webhook', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.queryByTestId('dest-webhook-secret')).toBeNull();

    fireEvent.change(screen.getByTestId('dest-return-method'), { target: { value: 'webhook' } });
    expect(screen.getByTestId('dest-webhook-secret')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('dest-return-method'), { target: { value: 'poll' } });
    expect(screen.queryByTestId('dest-webhook-secret')).toBeNull();
  });

  it('webhook_secret shows REDACTED placeholder in edit mode when API returned **REDACTED**', () => {
    render(
      <DestinationForm
        initial={{
          name: 'Existing',
          protocol: 'rest',
          endpoint_url: 'https://api.example.com',
          return_method: 'webhook',
          webhook_secret: '**REDACTED**',
          tls_required: true,
          enabled: true,
          expected_result_format: 'auto',
          result_timeout_hours: 24,
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    const secretInput = screen.getByTestId('dest-webhook-secret');
    expect(secretInput).toBeInTheDocument();
    expect(secretInput).toHaveAttribute('placeholder', 'REDACTED (leave blank to keep)');
  });

  // ── Validation ──────────────────────────────────────────────────────────────

  it('shows validation error when name is empty on submit', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://api.example.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Name is required')).toBeInTheDocument();
    });
  });

  it('shows validation error when dicomweb endpoint is empty on submit', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test Dest' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Endpoint URL is required')).toBeInTheDocument();
    });
  });

  it('shows validation error when endpoint does not start with https://', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test Dest' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'http://insecure.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Endpoint URL must start with https://')).toBeInTheDocument();
    });
  });

  it('AE title with space rejected by client-side validation', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'cstore' } });
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-ae-title'), { target: { value: 'VENDOR AI' } }); // space!
    fireEvent.change(screen.getByTestId('dest-host'), { target: { value: 'pacs.vendor.com' } });
    fireEvent.change(screen.getByTestId('dest-port'), { target: { value: '104' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('AE Title must not contain spaces')).toBeInTheDocument();
    });
  });

  it('AE title longer than 16 chars rejected', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'cstore' } });
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-ae-title'), { target: { value: 'TOOLONGAETITLEXXX' } });
    fireEvent.change(screen.getByTestId('dest-host'), { target: { value: 'pacs.vendor.com' } });
    fireEvent.change(screen.getByTestId('dest-port'), { target: { value: '104' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('AE Title must be 16 characters or fewer')).toBeInTheDocument();
    });
  });

  it('empty AE title rejected', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'cstore' } });
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-host'), { target: { value: 'pacs.vendor.com' } });
    fireEvent.change(screen.getByTestId('dest-port'), { target: { value: '104' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('AE Title is required')).toBeInTheDocument();
    });
  });

  // ── Submit payload correctness ────────────────────────────────────────────

  it('submit for cstore sends { protocol: "cstore", ae_title, host, port, enabled } with no is_active', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);

    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'cstore' } });
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'My PACS' } });
    fireEvent.change(screen.getByTestId('dest-ae-title'), { target: { value: 'VENDORAI' } });
    fireEvent.change(screen.getByTestId('dest-host'), { target: { value: 'pacs.vendor.com' } });
    fireEvent.change(screen.getByTestId('dest-port'), { target: { value: '104' } });

    fireEvent.submit(screen.getByTestId('destination-form'));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          protocol: 'cstore',
          ae_title: 'VENDORAI',
          host: 'pacs.vendor.com',
          port: 104,
          enabled: true,
        }),
      );
      // must NOT include is_active
      const call = onSubmit.mock.calls[0][0];
      expect(call).not.toHaveProperty('is_active');
    });
  });

  it('submit for rest sends { protocol: "rest", endpoint_url, credentials as plain string, enabled }', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);

    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'rest' } });
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Vendor REST' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://vendor.com/api' } });
    fireEvent.change(screen.getByTestId('dest-auth-type'), { target: { value: 'api_key' } });
    fireEvent.change(screen.getByTestId('dest-api-key'), { target: { value: 'sk-secret123' } });

    fireEvent.submit(screen.getByTestId('destination-form'));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          protocol: 'rest',
          endpoint_url: 'https://vendor.com/api',
          auth_credentials: 'sk-secret123',  // plain string, not { api_key: "..." }
          enabled: true,
        }),
      );
      const call = onSubmit.mock.calls[0][0];
      expect(call).not.toHaveProperty('is_active');
    });
  });

  it('submit for dicomweb with bearer_token sends credentials as plain string', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);

    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Vendor DW' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://vendor.com/wado' } });
    fireEvent.change(screen.getByTestId('dest-auth-type'), { target: { value: 'bearer_token' } });
    fireEvent.change(screen.getByTestId('dest-bearer-token'), { target: { value: 'my-bearer-abc' } });

    fireEvent.submit(screen.getByTestId('destination-form'));

    await waitFor(() => {
      const call = onSubmit.mock.calls[0][0];
      expect(call.auth_credentials).toBe('my-bearer-abc');
      expect(typeof call.auth_credentials).toBe('string');
    });
  });

  it('calls onSubmit with correct payload for plain dicomweb (no auth)', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Vendor X' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://vendor.com/api' } });
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'dicomweb' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Vendor X',
          endpoint_url: 'https://vendor.com/api',
          protocol: 'dicomweb',
          auth_type: 'none',
          enabled: true,
        }),
      );
    });
  });

  // ── API 422 error displayed in error div ──────────────────────────────────

  it('API 422 error displayed in error div', async () => {
    const onSubmit = jest.fn().mockRejectedValue(new Error('field: value invalid'));
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://test.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByTestId('form-error')).toBeInTheDocument();
      expect(screen.getByText('field: value invalid')).toBeInTheDocument();
    });
  });

  it('shows error from onSubmit rejection with generic message', async () => {
    const onSubmit = jest.fn().mockRejectedValue(new Error('Server error'));
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://test.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Server error')).toBeInTheDocument();
    });
  });

  // ── Pre-population ────────────────────────────────────────────────────────

  it('pre-populates dicomweb fields from initial prop', () => {
    render(
      <DestinationForm
        initial={{
          name: 'Existing Dest',
          protocol: 'dicomweb',
          endpoint_url: 'https://existing.com',
          auth_type: 'api_key',
          enabled: false,
          tls_required: true,
          return_method: 'none',
          expected_result_format: 'auto',
          result_timeout_hours: 24,
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('dest-name')).toHaveValue('Existing Dest');
    expect(screen.getByTestId('dest-endpoint')).toHaveValue('https://existing.com');
    expect(screen.getByTestId('dest-protocol')).toHaveValue('dicomweb');
    expect(screen.getByTestId('dest-api-key')).toBeInTheDocument();
  });

  it('pre-populates cstore fields from initial prop', () => {
    render(
      <DestinationForm
        initial={{
          name: 'PACS Dest',
          protocol: 'cstore',
          ae_title: 'MYAE',
          host: 'pacs.example.com',
          port: 104,
          enabled: true,
          tls_required: false,
          return_method: 'none',
          expected_result_format: 'auto',
          result_timeout_hours: 48,
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('dest-name')).toHaveValue('PACS Dest');
    expect(screen.getByTestId('dest-ae-title')).toHaveValue('MYAE');
    expect(screen.getByTestId('dest-host')).toHaveValue('pacs.example.com');
    expect(screen.getByTestId('dest-port')).toHaveValue(104);
  });

  it('pre-populates result config fields from initial prop', () => {
    render(
      <DestinationForm
        initial={{
          name: 'Dest',
          protocol: 'rest',
          endpoint_url: 'https://api.example.com',
          tls_required: true,
          enabled: true,
          return_method: 'webhook',
          expected_result_format: 'dicom_sr',
          result_timeout_hours: 48,
          webhook_secret: '**REDACTED**',
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('dest-return-method')).toHaveValue('webhook');
    expect(screen.getByTestId('dest-result-format')).toHaveValue('dicom_sr');
    expect(screen.getByTestId('dest-result-timeout')).toHaveValue(48);
    expect(screen.getByTestId('dest-webhook-secret')).toBeInTheDocument();
  });
});
