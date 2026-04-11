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

  it('renders the form', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('destination-form')).toBeInTheDocument();
  });

  it('shows Name, Protocol, Endpoint, Auth Type fields', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-name')).toBeInTheDocument();
    expect(screen.getByTestId('dest-protocol')).toBeInTheDocument();
    expect(screen.getByTestId('dest-endpoint')).toBeInTheDocument();
    expect(screen.getByTestId('dest-auth-type')).toBeInTheDocument();
  });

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
    // default is 'none'
    expect(screen.queryByTestId('dest-api-key')).toBeNull();
    expect(screen.queryByTestId('dest-bearer-token')).toBeNull();
  });

  it('calls onCancel when Cancel is clicked', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByText('Cancel'));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it('shows validation error when name is empty on submit', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://api.example.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Name is required')).toBeInTheDocument();
    });
  });

  it('shows validation error when endpoint is empty on submit', async () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test Dest' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Endpoint URL is required')).toBeInTheDocument();
    });
  });

  it('calls onSubmit with correct payload', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Vendor X' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://vendor.com/api' } });
    fireEvent.change(screen.getByTestId('dest-protocol'), { target: { value: 'rest' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'Vendor X',
          endpoint_url: 'https://vendor.com/api',
          protocol: 'rest',
          auth_type: 'none',
        }),
      );
    });
  });

  it('pre-populates fields from initial prop', () => {
    render(
      <DestinationForm
        initial={{
          name: 'Existing Dest',
          protocol: 'dicomweb',
          endpoint_url: 'https://existing.com',
          auth_type: 'api_key',
          is_active: false,
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('dest-name')).toHaveValue('Existing Dest');
    expect(screen.getByTestId('dest-endpoint')).toHaveValue('https://existing.com');
    expect(screen.getByTestId('dest-protocol')).toHaveValue('dicomweb');
    // api_key selected → shows credential field
    expect(screen.getByTestId('dest-api-key')).toBeInTheDocument();
  });

  it('shows error from onSubmit rejection', async () => {
    const onSubmit = jest.fn().mockRejectedValue(new Error('Server error'));
    render(<DestinationForm onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('dest-name'), { target: { value: 'Test' } });
    fireEvent.change(screen.getByTestId('dest-endpoint'), { target: { value: 'https://test.com' } });
    fireEvent.submit(screen.getByTestId('destination-form'));
    await waitFor(() => {
      expect(screen.getByText('Server error')).toBeInTheDocument();
    });
  });

  it('renders with custom submitLabel', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} submitLabel="Update" />);
    expect(screen.getByText('Update')).toBeInTheDocument();
  });

  it('renders active toggle', () => {
    render(<DestinationForm onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('dest-active-toggle')).toBeInTheDocument();
  });
});
