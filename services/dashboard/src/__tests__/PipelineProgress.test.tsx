import React from 'react';
import { render, screen } from '@testing-library/react';
import '@testing-library/jest-dom';
import { PipelineProgress, STUCK_THRESHOLD_SECONDS } from '@/components/PipelineProgress';

function oldTimestamp(): string {
  return new Date(Date.now() - (STUCK_THRESHOLD_SECONDS + 10) * 1000).toISOString();
}

function recentTimestamp(): string {
  return new Date(Date.now() - 5 * 1000).toISOString();
}

describe('PipelineProgress', () => {
  it('renders without crashing for each status', () => {
    const statuses = ['received', 'anonymising', 'anonymised', 'delivered', 'restoring', 'restored'];
    statuses.forEach((status) => {
      const { unmount } = render(<PipelineProgress status={status} />);
      unmount();
    });
  });

  it('shows "Delayed" label when status=anonymising and updatedAt is old', () => {
    render(<PipelineProgress status="anonymising" updatedAt={oldTimestamp()} />);
    expect(screen.getByTestId('delayed-label')).toBeInTheDocument();
    expect(screen.getByTestId('delayed-label')).toHaveTextContent('Delayed');
  });

  it('does NOT show "Delayed" when status=anonymising and updatedAt is recent', () => {
    render(<PipelineProgress status="anonymising" updatedAt={recentTimestamp()} />);
    expect(screen.queryByTestId('delayed-label')).toBeNull();
  });

  it('shows "Delayed" label when status=restoring and updatedAt is old', () => {
    render(<PipelineProgress status="restoring" updatedAt={oldTimestamp()} />);
    expect(screen.getByTestId('delayed-label')).toBeInTheDocument();
  });

  it('does NOT show "Delayed" for terminal status restored, even with old updatedAt', () => {
    render(<PipelineProgress status="restored" updatedAt={oldTimestamp()} />);
    expect(screen.queryByTestId('delayed-label')).toBeNull();
  });

  it('does NOT show "Delayed" when updatedAt is null', () => {
    render(<PipelineProgress status="anonymising" updatedAt={null} />);
    expect(screen.queryByTestId('delayed-label')).toBeNull();
  });

  it('renders 6 step elements', () => {
    render(<PipelineProgress status="received" />);
    const steps = ['received', 'anonymising', 'anonymised', 'delivered', 'restoring', 'restored'];
    steps.forEach((key) => {
      expect(screen.getByTestId(`step-${key}`)).toBeInTheDocument();
    });
  });
});
