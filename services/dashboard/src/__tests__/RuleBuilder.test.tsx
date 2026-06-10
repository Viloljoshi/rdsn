import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { RuleBuilder } from '@/components/RuleBuilder';

const DESTINATIONS = [
  { id: 1, name: 'Vendor A' },
  { id: 2, name: 'Vendor B' },
];

const PROFILES = [
  { id: 10, name: 'Strict' },
  { id: 11, name: 'Research' },
];

function noop() { return Promise.resolve(); }
const onCancel = jest.fn();

describe('RuleBuilder', () => {
  beforeEach(() => {
    onCancel.mockClear();
  });

  it('renders the form', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('rule-builder')).toBeInTheDocument();
  });

  it('renders Name, Priority, Destination, Profile fields', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('rule-name')).toBeInTheDocument();
    expect(screen.getByTestId('rule-priority')).toBeInTheDocument();
    expect(screen.getByTestId('rule-destination')).toBeInTheDocument();
    expect(screen.getByTestId('rule-profile')).toBeInTheDocument();
  });

  it('lists destination options', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    const select = screen.getByTestId('rule-destination');
    expect(select).toHaveTextContent('Vendor A');
    expect(select).toHaveTextContent('Vendor B');
  });

  it('lists profile options', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    const select = screen.getByTestId('rule-profile');
    expect(select).toHaveTextContent('Strict');
    expect(select).toHaveTextContent('Research');
  });

  it('calls onCancel when Cancel is clicked', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByText('Cancel'));
    expect(onCancel).toHaveBeenCalledTimes(1);
  });

  it('shows error when name is empty on submit', async () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(screen.getByText('Name is required')).toBeInTheDocument();
    });
  });

  it('shows error when destination is not selected on submit', async () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'CT Rule' } });
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(screen.getByText('Destination is required')).toBeInTheDocument();
    });
  });

  it('can add and remove a condition', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    expect(screen.queryByTestId('condition-row-0')).toBeNull();

    fireEvent.click(screen.getByTestId('add-condition'));
    expect(screen.getByTestId('condition-row-0')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('remove-condition-0'));
    expect(screen.queryByTestId('condition-row-0')).toBeNull();
  });

  it('calls onSubmit with correct payload', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'CT to Vendor A' } });
    fireEvent.change(screen.getByTestId('rule-destination'), { target: { value: '1' } });
    fireEvent.change(screen.getByTestId('rule-priority'), { target: { value: '5' } });
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          name: 'CT to Vendor A',
          destination_id: 1,
          priority: 5,
          conditions: [],
        }),
      );
    });
  });

  it('shows empty state text when no conditions', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByText('No conditions — rule matches all studies')).toBeInTheDocument();
  });

  it('condition tag defaults to Modality and shows pill toggle for value', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByTestId('add-condition'));
    // Tag select starts at Modality
    expect(screen.getByTestId('condition-tag-0')).toHaveValue('Modality');
    // Modality now renders pill buttons, not a select/input
    expect(screen.getByTestId('condition-modality-pills-0')).toBeInTheDocument();
    // All 10 standard modality codes are rendered as pills
    const codes = ['CT', 'MR', 'PT', 'US', 'DX', 'CR', 'MG', 'NM', 'XA', 'RF'];
    for (const code of codes) {
      expect(screen.getByTestId(`modality-pill-${code}-0`)).toBeInTheDocument();
    }
  });

  it('clicking a Modality pill selects it; clicking again deselects it', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByTestId('add-condition'));
    const ctPill = screen.getByTestId('modality-pill-CT-0');
    // Initially unselected
    expect(ctPill).not.toHaveClass('bg-indigo-600');
    // Select CT
    fireEvent.click(ctPill);
    expect(ctPill).toHaveClass('bg-indigo-600');
    // Deselect CT
    fireEvent.click(ctPill);
    expect(ctPill).not.toHaveClass('bg-indigo-600');
  });

  it('submits Modality condition as array when pills are selected', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'CT or MR Rule' } });
    fireEvent.change(screen.getByTestId('rule-destination'), { target: { value: '1' } });
    fireEvent.click(screen.getByTestId('add-condition'));
    fireEvent.click(screen.getByTestId('modality-pill-CT-0'));
    fireEvent.click(screen.getByTestId('modality-pill-MR-0'));
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          conditions: [{ tag: 'Modality', value: ['CT', 'MR'] }],
        }),
      );
    });
  });

  it('shows validation error when Modality condition has no pills selected', async () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'Empty Modality' } });
    fireEvent.change(screen.getByTestId('rule-destination'), { target: { value: '1' } });
    fireEvent.click(screen.getByTestId('add-condition'));
    // Don't select any pills
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(screen.getByText('All conditions must have a value')).toBeInTheDocument();
    });
  });

  it('pre-populates Modality pill from legacy string value in initial prop', () => {
    render(
      <RuleBuilder
        initial={{
          name: 'CT Rule',
          priority: 10,
          destination_id: 1,
          conditions: [{ tag: 'Modality', value: 'CT' }],
          enabled: true,
        }}
        destinations={DESTINATIONS}
        profiles={PROFILES}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    // Legacy string "CT" should be coerced to ["CT"] and CT pill should be selected
    expect(screen.getByTestId('modality-pill-CT-0')).toHaveClass('bg-indigo-600');
    expect(screen.getByTestId('modality-pill-MR-0')).not.toHaveClass('bg-indigo-600');
  });

  it('pre-populates Modality pills from array value in initial prop', () => {
    render(
      <RuleBuilder
        initial={{
          name: 'CT or MR Rule',
          priority: 10,
          destination_id: 1,
          conditions: [{ tag: 'Modality', value: ['CT', 'MR'] }],
          enabled: true,
        }}
        destinations={DESTINATIONS}
        profiles={PROFILES}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('modality-pill-CT-0')).toHaveClass('bg-indigo-600');
    expect(screen.getByTestId('modality-pill-MR-0')).toHaveClass('bg-indigo-600');
    expect(screen.getByTestId('modality-pill-PT-0')).not.toHaveClass('bg-indigo-600');
  });

  it('condition value is free-text input for non-Modality tags', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByTestId('add-condition'));
    fireEvent.change(screen.getByTestId('condition-tag-0'), { target: { value: 'StudyDescription' } });
    const valueField = screen.getByTestId('condition-value-0');
    expect(valueField.tagName).toBe('INPUT');
  });

  it('pre-populates from initial prop', () => {
    render(
      <RuleBuilder
        initial={{
          name: 'Pre-filled Rule',
          priority: 3,
          destination_id: 2,
          profile_id: 11,
          conditions: [],
          enabled: true,
        }}
        destinations={DESTINATIONS}
        profiles={PROFILES}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('rule-name')).toHaveValue('Pre-filled Rule');
    expect(screen.getByTestId('rule-priority')).toHaveValue(3);
    expect(screen.getByTestId('rule-destination')).toHaveValue('2');
    expect(screen.getByTestId('rule-profile')).toHaveValue('11');
  });

  it('renders with custom submitLabel', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} submitLabel="Update Rule" />);
    expect(screen.getByText('Update Rule')).toBeInTheDocument();
  });

  // ── Result-return protocol selection (C-STORE vs DICOMweb STOW-RS) ──────────

  it('result-return defaults to C-STORE and shows AE/host/port fields', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    expect(screen.getByTestId('result-protocol')).toHaveValue('cstore');
    expect(screen.getByTestId('result-ae-title')).toBeInTheDocument();
    expect(screen.getByTestId('result-host')).toBeInTheDocument();
    expect(screen.getByTestId('result-port')).toBeInTheDocument();
    expect(screen.queryByTestId('result-endpoint-url')).not.toBeInTheDocument();
  });

  it('switching result-return protocol to dicomweb swaps to the STOW-RS URL field', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('result-protocol'), { target: { value: 'dicomweb' } });
    expect(screen.getByTestId('result-endpoint-url')).toBeInTheDocument();
    expect(screen.queryByTestId('result-ae-title')).not.toBeInTheDocument();
    expect(screen.queryByTestId('result-host')).not.toBeInTheDocument();
  });

  it('submits a cstore result_return_ae_override with protocol', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'R' } });
    fireEvent.change(screen.getByTestId('rule-destination'), { target: { value: '1' } });
    fireEvent.change(screen.getByTestId('result-ae-title'), { target: { value: 'MYPACS' } });
    fireEvent.change(screen.getByTestId('result-host'), { target: { value: 'pacs.example.com' } });
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          result_return_ae_override: {
            protocol: 'cstore',
            ae_title: 'MYPACS',
            host: 'pacs.example.com',
            port: 11112,
          },
        }),
      );
    });
  });

  it('submits a dicomweb result_return_ae_override with endpoint_url', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined);
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={onSubmit} onCancel={onCancel} />);
    fireEvent.change(screen.getByTestId('rule-name'), { target: { value: 'R' } });
    fireEvent.change(screen.getByTestId('rule-destination'), { target: { value: '1' } });
    fireEvent.change(screen.getByTestId('result-protocol'), { target: { value: 'dicomweb' } });
    fireEvent.change(screen.getByTestId('result-endpoint-url'), {
      target: { value: 'https://pacs.example.com/dicomweb' },
    });
    fireEvent.submit(screen.getByTestId('rule-builder'));
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          result_return_ae_override: {
            protocol: 'dicomweb',
            endpoint_url: 'https://pacs.example.com/dicomweb',
          },
        }),
      );
    });
  });

  it('pre-populates a dicomweb override from the initial prop', () => {
    render(
      <RuleBuilder
        destinations={DESTINATIONS}
        profiles={PROFILES}
        initial={{
          name: 'R',
          priority: 10,
          destination_id: 1,
          profile_id: null,
          conditions: [],
          enabled: true,
          assurance_enabled: false,
          result_return_enabled: true,
          result_return_ae_override: { protocol: 'dicomweb', endpoint_url: 'https://x.example.com/dicomweb' },
        }}
        onSubmit={noop}
        onCancel={onCancel}
      />,
    );
    expect(screen.getByTestId('result-protocol')).toHaveValue('dicomweb');
    expect(screen.getByTestId('result-endpoint-url')).toHaveValue('https://x.example.com/dicomweb');
  });
});
