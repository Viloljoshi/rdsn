import { authToken } from '@/lib/auth-token';

// Mock global fetch before importing api-client so the module-level reference is patched
const mockFetch = jest.fn();
global.fetch = mockFetch as typeof fetch;

// api-client is imported after fetch is patched
import { apiFetch } from '@/lib/api-client';

beforeEach(() => {
  authToken.clear();
  mockFetch.mockReset();
  mockFetch.mockResolvedValue({ ok: true, json: async () => ({}) } as Response);
});

describe('apiFetch', () => {
  it('sends Authorization: Bearer header when a token is set', async () => {
    authToken.set('my-token');
    await apiFetch('/studies');

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>)['Authorization']).toBe('Bearer my-token');
  });

  it('does NOT send Authorization header when no token is set', async () => {
    await apiFetch('/studies');

    const [, init] = mockFetch.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Record<string, string>)['Authorization']).toBeUndefined();
  });

  it('prepends NEXT_PUBLIC_API_URL to the path', async () => {
    process.env.NEXT_PUBLIC_API_URL = 'http://test-gateway:8000';
    await apiFetch('/health/live');

    const [url] = mockFetch.mock.calls[0] as [string];
    expect(url).toBe('http://test-gateway:8000/health/live');
  });
});
