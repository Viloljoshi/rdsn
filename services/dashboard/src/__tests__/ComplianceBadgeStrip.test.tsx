import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';

describe('ComplianceBadgeStrip', () => {
  it('renders all five badge labels', () => {
    render(<ComplianceBadgeStrip />);
    expect(screen.getByText('HIPAA')).toBeInTheDocument();
    expect(screen.getByText('GDPR')).toBeInTheDocument();
    expect(screen.getByText('APA 1988')).toBeInTheDocument();
    expect(screen.getByText('DPDP 2023')).toBeInTheDocument();
    expect(screen.getByText('IT Act')).toBeInTheDocument();
  });

  it('renders five badge elements', () => {
    render(<ComplianceBadgeStrip />);
    expect(screen.getAllByTestId('compliance-badge')).toHaveLength(5);
  });

  it('includes tooltip text for Australian Privacy Act badge', () => {
    render(<ComplianceBadgeStrip />);
    const apaBadge = screen.getByText('APA 1988');
    expect(apaBadge).toHaveAttribute('title');
    expect(apaBadge.getAttribute('title')).toMatch(/Australian Privacy Act/i);
  });
});
