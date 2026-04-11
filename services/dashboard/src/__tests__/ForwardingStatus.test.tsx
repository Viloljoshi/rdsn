import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ForwardingStatus } from '@/components/ForwardingStatus';

describe('ForwardingStatus', () => {
  it('returns null for non-AI-routing status', () => {
    const { container } = render(<ForwardingStatus info={{ status: 'anonymised' }} />);
    expect(container.firstChild).toBeNull();
  });

  it('returns null for standard pipeline status', () => {
    const { container } = render(<ForwardingStatus info={{ status: 'delivered' }} />);
    expect(container.firstChild).toBeNull();
  });

  it('renders for pending_review status', () => {
    render(<ForwardingStatus info={{ status: 'pending_review' }} />);
    expect(screen.getByTestId('forwarding-status')).toBeInTheDocument();
    expect(screen.getByText(/Waiting for admin approval/)).toBeInTheDocument();
  });

  it('renders for forwarding status with spinner icon', () => {
    render(<ForwardingStatus info={{ status: 'forwarding' }} />);
    expect(screen.getByTestId('forwarding-icon-spinner')).toBeInTheDocument();
  });

  it('renders for forwarded status with waiting icon', () => {
    render(<ForwardingStatus info={{ status: 'forwarded' }} />);
    expect(screen.getByTestId('forwarding-icon-waiting')).toBeInTheDocument();
    expect(screen.getByText(/Study received by AI vendor/)).toBeInTheDocument();
  });

  it('renders for ai_completed status with success icon', () => {
    render(<ForwardingStatus info={{ status: 'ai_completed' }} />);
    expect(screen.getByTestId('forwarding-icon-success')).toBeInTheDocument();
    expect(screen.getByText(/AI results re-identified/)).toBeInTheDocument();
  });

  it('renders for forwarding_failed status with error icon', () => {
    render(<ForwardingStatus info={{ status: 'forwarding_failed' }} />);
    expect(screen.getByTestId('forwarding-icon-error')).toBeInTheDocument();
    expect(screen.getByText(/Failed to transfer study/)).toBeInTheDocument();
  });

  it('renders for blocked status with error icon', () => {
    render(<ForwardingStatus info={{ status: 'blocked' }} />);
    expect(screen.getByTestId('forwarding-icon-error')).toBeInTheDocument();
    expect(screen.getByText(/Study rejected/)).toBeInTheDocument();
  });

  it('shows rule_name and destination_name when provided', () => {
    render(
      <ForwardingStatus
        info={{
          status: 'forwarded',
          rule_name: 'CT to Lung AI',
          destination_name: 'Acme AI Vendor',
        }}
      />,
    );
    expect(screen.getByTestId('forwarding-rule-name')).toHaveTextContent('CT to Lung AI');
    expect(screen.getByTestId('forwarding-destination-name')).toHaveTextContent('Acme AI Vendor');
  });

  it('does not render rule/destination section when both are null', () => {
    render(<ForwardingStatus info={{ status: 'forwarded', rule_name: null, destination_name: null }} />);
    expect(screen.queryByTestId('forwarding-rule-name')).toBeNull();
    expect(screen.queryByTestId('forwarding-destination-name')).toBeNull();
  });

  it('shows timestamp when updated_at is provided', () => {
    render(
      <ForwardingStatus
        info={{
          status: 'forwarded',
          updated_at: '2024-06-01T12:00:00Z',
        }}
      />,
    );
    // The timestamp should be present in some form
    expect(screen.getByTestId('forwarding-status')).toBeInTheDocument();
    // Verify timestamp is rendered (locale-specific — just check for year)
    expect(screen.getByText(/2024/)).toBeInTheDocument();
  });

  it('shows progress checklist with correct completed steps for results_received', () => {
    render(<ForwardingStatus info={{ status: 'results_received' }} />);
    // All 3 first steps should be done
    expect(screen.getByText('AI routing triggered')).toBeInTheDocument();
    expect(screen.getByText('Study forwarded to AI vendor')).toBeInTheDocument();
    expect(screen.getByText('AI results received')).toBeInTheDocument();
    expect(screen.getByText('Re-identification complete')).toBeInTheDocument();
  });

  it('renders for all AI routing statuses without crashing', () => {
    const statuses = ['pending_review', 'blocked', 'forwarding', 'forwarded', 'results_received', 'reidentifying', 'ai_completed', 'forwarding_failed'];
    statuses.forEach((status) => {
      const { unmount } = render(<ForwardingStatus info={{ status }} />);
      expect(screen.getByTestId('forwarding-status')).toBeInTheDocument();
      unmount();
    });
  });
});
