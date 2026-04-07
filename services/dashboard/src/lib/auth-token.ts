/**
 * In-memory JWT token store.
 *
 * Stored at module level — XSS-safe (not in localStorage/sessionStorage),
 * survives SPA navigation, lost on page refresh (acceptable for demo).
 */

let _token: string | null = null;

export const authToken = {
  get(): string | null {
    return _token;
  },
  set(token: string): void {
    _token = token;
  },
  clear(): void {
    _token = null;
  },
};
