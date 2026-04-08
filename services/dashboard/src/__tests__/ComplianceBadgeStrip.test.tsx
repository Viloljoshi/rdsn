import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ComplianceBadgeStrip } from '@/components/ComplianceBadgeStrip';

describe('ComplianceBadgeStrip', () => {
  it('renders all four badge labels', () => {
    render(<ComplianceBadgeStrip />);
    expect(screen.getByText('HIPAA')).toBeInTheDocument();
    expect(screen.getByText('GDPR')).toBeInTheDocument();
    expect(screen.getByText('DPDP 2023')).toBeInTheDocument();
    expect(screen.getByText('IT Act 2000')).toBeInTheDocument();
  });

  it('renders all four visible sub-labels without hover', () => {
    render(<ComplianceBadgeStrip />);
    const subLabels = screen.getAllByTestId('compliance-sublabel');
    expect(subLabels).toHaveLength(4);
    expect(subLabels[0]).toHaveTextContent('Health Data Privacy');
    expect(subLabels[1]).toHaveTextContent('EU Data Protection');
    expect(subLabels[2]).toHaveTextContent('India Data Privacy');
    expect(subLabels[3]).toHaveTextContent('India IT Compliance');
  });

  it('sub-labels are visible in the DOM (not hidden)', () => {
    render(<ComplianceBadgeStrip />);
    screen.getAllByTestId('compliance-sublabel').forEach((el) => {
      expect(el).toBeVisible();
    });
  });
});
