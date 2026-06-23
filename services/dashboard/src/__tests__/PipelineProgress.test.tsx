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
    const statuses = [
      'received', 'anonymising', 'anonymised', 'delivered', 'restoring', 'restored',
      'pending_review', 'forwarding', 'forwarded', 'ai_completed',
      'ai_result_received', 'ai_result_available', 'ai_result_delivered', 'ai_result_failed',
    ];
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

  it('renders the 6 unified-flow step elements', () => {
    render(<PipelineProgress status="received" />);
    const steps = ['received', 'anonymised', 'forwarded_ai', 'ai_results', 'reidentified', 'returned'];
    steps.forEach((key) => {
      expect(screen.getByTestId(`step-${key}`)).toBeInTheDocument();
    });
  });

  // Every study — including legacy/standard statuses — renders the single AI journey,
  // never a separate Restoring/Restored variant.
  it('shows the unified AI journey labels for a standard "delivered" status', () => {
    render(<PipelineProgress status="delivered" />);
    expect(screen.getByText('Forwarded to AI')).toBeInTheDocument();
    expect(screen.getByText('Returned to PACS')).toBeInTheDocument();
    expect(screen.queryByText('Restoring')).toBeNull();
    expect(screen.queryByText('Restored')).toBeNull();
  });

  it('still shows "Anonymised" label for anonymised status', () => {
    render(<PipelineProgress status="anonymised" />);
    expect(screen.getByText('Anonymised')).toBeInTheDocument();
  });

  // AI routing studies — concise single-row end-to-end stepper
  it('renders the concise AI stepper for pending_review status', () => {
    render(<PipelineProgress status="pending_review" />);
    expect(screen.getByText('Received')).toBeInTheDocument();
    expect(screen.getByText('Forwarded to AI')).toBeInTheDocument();
    expect(screen.getByText('Returned to PACS')).toBeInTheDocument();
    expect(screen.queryByText('Assuring')).toBeNull();
    expect(screen.queryByText('Assured')).toBeNull();
  });

  it('renders the concise AI stepper for forwarding status', () => {
    render(<PipelineProgress status="forwarding" />);
    expect(screen.getByText('Forwarded to AI')).toBeInTheDocument();
    expect(screen.getByText('AI Results')).toBeInTheDocument();
    expect(screen.queryByText('Assuring')).toBeNull();
    expect(screen.queryByText('Assured')).toBeNull();
  });

  // ai_result_* statuses — must render AI pipeline, not standard
  it('renders AI pipeline (not standard 6-step tracker) for ai_result_received', () => {
    render(<PipelineProgress status="ai_result_received" />);
    expect(screen.getByTestId('ai-pipeline-progress')).toBeInTheDocument();
    // Standard step circles must not be present
    expect(screen.queryByTestId('step-anonymising')).toBeNull();
  });

  it('renders AI pipeline for ai_result_available', () => {
    render(<PipelineProgress status="ai_result_available" />);
    expect(screen.getByTestId('ai-pipeline-progress')).toBeInTheDocument();
  });

  it('renders AI pipeline for ai_result_delivered', () => {
    render(<PipelineProgress status="ai_result_delivered" />);
    expect(screen.getByTestId('ai-pipeline-progress')).toBeInTheDocument();
  });

  it('renders AI pipeline for ai_result_failed', () => {
    render(<PipelineProgress status="ai_result_failed" />);
    expect(screen.getByTestId('ai-pipeline-progress')).toBeInTheDocument();
  });

  it('renders the concise AI stepper (no Assuring/Assured prefix) for ai_result_received', () => {
    render(<PipelineProgress status="ai_result_received" />);
    expect(screen.getByText('Returned to PACS')).toBeInTheDocument();
    expect(screen.queryByText('Assuring')).toBeNull();
    expect(screen.queryByText('Assured')).toBeNull();
  });

  // forwarding_failed regression — must still show error state (not all-complete)
  it('still renders AI pipeline with failed label for forwarding_failed', () => {
    render(<PipelineProgress status="forwarding_failed" />);
    expect(screen.getByTestId('ai-pipeline-progress')).toBeInTheDocument();
    expect(screen.getByTestId('failed-label')).toBeInTheDocument();
  });
});
