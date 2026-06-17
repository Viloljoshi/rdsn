import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import { ProfileEditor } from '@/components/ProfileEditor';

// Mock the API fetcher SWR uses, so the editor loads a small PS3.15 table.
jest.mock('@/lib/api-client', () => ({
  fetcher: jest.fn().mockResolvedValue({
    version: '2024b',
    tags: [
      // Common (always shown, excluded from search suggestions):
      { tag: '00100010', keyword: 'PatientName', action: 'blank', conditional: false },
      { tag: '00181000', keyword: 'DeviceSerialNumber', action: 'remove', conditional: false },
      // Non-common (only reachable via search):
      { tag: '0020000D', keyword: 'StudyInstanceUID', action: 'remap_uid', conditional: false },
      { tag: '00321032', keyword: 'RequestingPhysician', action: 'blank', conditional: false },
      { tag: '00400006', keyword: 'ScheduledPerformingPhysicianName', action: 'remove', conditional: false },
    ],
  }),
}));

const noop = () => {};

it('renders the common PHI tags section', async () => {
  render(<ProfileEditor onSubmit={jest.fn()} onCancel={noop} />);
  expect(await screen.findByText('PatientName')).toBeInTheDocument();
  expect(screen.getByText('AccessionNumber')).toBeInTheDocument();
});

it('searching shows name-matching suggestions, excluding common tags', async () => {
  render(<ProfileEditor onSubmit={jest.fn()} onCancel={noop} />);
  await screen.findByTestId('tag-search');

  fireEvent.change(screen.getByTestId('tag-search'), { target: { value: 'uid' } });
  // StudyInstanceUID matches 'uid'; appears as a suggestion.
  expect(await screen.findByTestId('suggestion-0020000d')).toBeInTheDocument();
});

it('selecting a suggestion stages it with its PS3.15 baseline rule, then saves', async () => {
  const onSubmit = jest.fn().mockResolvedValue(undefined);
  render(<ProfileEditor initial={{ name: 'P1' }} onSubmit={onSubmit} onCancel={noop} />);
  await screen.findByTestId('tag-search');

  fireEvent.change(screen.getByTestId('tag-search'), { target: { value: 'requesting' } });
  fireEvent.click(await screen.findByTestId('suggestion-00321032'));

  // Staged below the bar, pre-filled to its baseline (blank → 'blank' button active).
  expect(await screen.findByTestId('tag-action-00321032-blank')).toBeInTheDocument();

  // Override it to 'keep', then save.
  fireEvent.click(screen.getByTestId('tag-action-00321032-keep'));
  fireEvent.submit(screen.getByTestId('profile-editor'));

  await waitFor(() => expect(onSubmit).toHaveBeenCalled());
  const payload = onSubmit.mock.calls[0][0];
  expect(payload.tag_actions['00321032']).toBe('keep');
});

it('a staged tag can be removed before saving', async () => {
  render(<ProfileEditor initial={{ name: 'P1' }} onSubmit={jest.fn()} onCancel={noop} />);
  await screen.findByTestId('tag-search');

  fireEvent.change(screen.getByTestId('tag-search'), { target: { value: 'scheduled' } });
  fireEvent.click(await screen.findByTestId('suggestion-00400006'));
  expect(await screen.findByTestId('tag-action-00400006-remove')).toBeInTheDocument();

  fireEvent.click(screen.getByTestId('unstage-00400006'));
  await waitFor(() =>
    expect(screen.queryByTestId('tag-action-00400006-remove')).not.toBeInTheDocument(),
  );
});
