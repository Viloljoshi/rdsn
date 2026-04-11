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

  it('condition tag defaults to Modality and shows select for value', () => {
    render(<RuleBuilder destinations={DESTINATIONS} profiles={PROFILES} onSubmit={noop} onCancel={onCancel} />);
    fireEvent.click(screen.getByTestId('add-condition'));
    // Tag select starts at Modality
    expect(screen.getByTestId('condition-tag-0')).toHaveValue('Modality');
    // Value for Modality is a select (not free text)
    const valueField = screen.getByTestId('condition-value-0');
    expect(valueField.tagName).toBe('SELECT');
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
});
