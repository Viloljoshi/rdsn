import { authToken } from '@/lib/auth-token';

// Re-import the module fresh for each test to avoid cross-test state leakage
beforeEach(() => {
  authToken.clear();
});

describe('authToken', () => {
  it('returns null before any token is set', () => {
    expect(authToken.get()).toBeNull();
  });

  it('set() + get() returns the stored token', () => {
    authToken.set('abc');
    expect(authToken.get()).toBe('abc');
  });

  it('clear() resets the token to null', () => {
    authToken.set('abc');
    authToken.clear();
    expect(authToken.get()).toBeNull();
  });

  it('set() overwrites a previously stored token', () => {
    authToken.set('first');
    authToken.set('second');
    expect(authToken.get()).toBe('second');
  });
});
