import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { StatusBadge } from '@/components/StatusBadge';

const STATUSES = [
  'received',
  'anonymising',
  'anonymised',
  'delivered',
  'restoring',
  'restored',
];

describe('StatusBadge', () => {
  it.each(STATUSES)('renders without crashing for status=%s', (status) => {
    render(<StatusBadge status={status} />);
    expect(screen.getByTestId('status-badge')).toBeInTheDocument();
  });

  it('renders the correct data-status attribute', () => {
    render(<StatusBadge status="anonymised" />);
    expect(screen.getByTestId('status-badge')).toHaveAttribute('data-status', 'anonymised');
  });

  it('renders different classes for different statuses', () => {
    const { rerender } = render(<StatusBadge status="anonymised" />);
    const anonymisedClass = screen.getByTestId('status-badge').className;

    rerender(<StatusBadge status="restored" />);
    const restoredClass = screen.getByTestId('status-badge').className;

    expect(anonymisedClass).not.toBe(restoredClass);
  });

  it('shows spinner element for anonymising when showSpinner=true', () => {
    const { container } = render(<StatusBadge status="anonymising" showSpinner />);
    // Spinner is rendered as an inner span with animate-spin class
    const spinner = container.querySelector('.animate-spin');
    expect(spinner).toBeInTheDocument();
  });

  it('does NOT show spinner for terminal status anonymised', () => {
    const { container } = render(<StatusBadge status="anonymised" showSpinner />);
    expect(container.querySelector('.animate-spin')).toBeNull();
  });
});
