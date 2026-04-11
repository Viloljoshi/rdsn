import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ReviewCard } from '@/components/ReviewCard';
import type { ReviewStudy } from '@/components/ReviewCard';

const STUDY: ReviewStudy = {
  alias_id: '550e8400-e29b-41d4-a716-446655440000',
  modality: 'US',
  study_description: 'Abdomen Ultrasound',
  rule_name: 'US to Vendor AI',
  destination_name: 'Vendor AI',
  updated_at: '2024-06-01T12:00:00Z',
};

const noopApprove = jest.fn().mockResolvedValue(undefined);
const noopReject = jest.fn().mockResolvedValue(undefined);

beforeEach(() => {
  noopApprove.mockClear();
  noopReject.mockClear();
});

describe('ReviewCard', () => {
  it('renders study metadata', () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    expect(screen.getByTestId(`review-card-${STUDY.alias_id}`)).toBeInTheDocument();
    expect(screen.getByText('US')).toBeInTheDocument();
    expect(screen.getByText('Abdomen Ultrasound')).toBeInTheDocument();
    // Rule name appears as nested span inside "Matched rule: US to Vendor AI"
    expect(screen.getByText('US to Vendor AI')).toBeInTheDocument();
    // Destination name — only the exact "Vendor AI" span
    expect(screen.getByText('Vendor AI')).toBeInTheDocument();
  });

  it('shows approve and reject buttons', () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    expect(screen.getByTestId(`approve-btn-${STUDY.alias_id}`)).toBeInTheDocument();
    expect(screen.getByTestId(`reject-btn-${STUDY.alias_id}`)).toBeInTheDocument();
  });

  it('shows confirmation prompt on approve click', () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`approve-btn-${STUDY.alias_id}`));
    expect(screen.getByText('Forward to AI vendor?')).toBeInTheDocument();
    expect(screen.getByTestId(`confirm-approve-${STUDY.alias_id}`)).toBeInTheDocument();
  });

  it('shows confirmation prompt on reject click', () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`reject-btn-${STUDY.alias_id}`));
    expect(screen.getByText('Block this study?')).toBeInTheDocument();
    expect(screen.getByTestId(`confirm-reject-${STUDY.alias_id}`)).toBeInTheDocument();
  });

  it('can cancel confirmation and return to action buttons', () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`approve-btn-${STUDY.alias_id}`));
    fireEvent.click(screen.getByText('Cancel'));
    expect(screen.getByTestId(`approve-btn-${STUDY.alias_id}`)).toBeInTheDocument();
  });

  it('calls onApprove and disappears when confirmed', async () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`approve-btn-${STUDY.alias_id}`));
    fireEvent.click(screen.getByTestId(`confirm-approve-${STUDY.alias_id}`));
    await waitFor(() => {
      expect(noopApprove).toHaveBeenCalledWith(STUDY.alias_id);
    });
    await waitFor(() => {
      expect(screen.queryByTestId(`review-card-${STUDY.alias_id}`)).toBeNull();
    });
  });

  it('calls onReject and disappears when confirmed', async () => {
    render(<ReviewCard study={STUDY} onApprove={noopApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`reject-btn-${STUDY.alias_id}`));
    fireEvent.click(screen.getByTestId(`confirm-reject-${STUDY.alias_id}`));
    await waitFor(() => {
      expect(noopReject).toHaveBeenCalledWith(STUDY.alias_id);
    });
    await waitFor(() => {
      expect(screen.queryByTestId(`review-card-${STUDY.alias_id}`)).toBeNull();
    });
  });

  it('shows error message when onApprove throws', async () => {
    const failApprove = jest.fn().mockRejectedValue(new Error('Server error'));
    render(<ReviewCard study={STUDY} onApprove={failApprove} onReject={noopReject} />);
    fireEvent.click(screen.getByTestId(`approve-btn-${STUDY.alias_id}`));
    fireEvent.click(screen.getByTestId(`confirm-approve-${STUDY.alias_id}`));
    await waitFor(() => {
      expect(screen.getByText('Server error')).toBeInTheDocument();
    });
  });

  it('renders without modality or description gracefully', () => {
    const minimal: ReviewStudy = {
      alias_id: 'aaaabbbb-0000-0000-0000-000000000001',
      modality: null,
      study_description: null,
      rule_name: null,
      destination_name: null,
      updated_at: null,
    };
    render(<ReviewCard study={minimal} onApprove={noopApprove} onReject={noopReject} />);
    expect(screen.getByTestId(`review-card-${minimal.alias_id}`)).toBeInTheDocument();
    expect(screen.getByText('No study description')).toBeInTheDocument();
  });
});
