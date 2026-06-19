/**
 * API client — wraps fetch to attach the Bearer token and base URL.
 *
 * All dashboard components call apiFetch() rather than fetch() directly so
 * the token attachment and base URL are centralised in one place.
 */

import { authToken } from './auth-token';

// Read at module level — NEXT_PUBLIC_* vars are baked in at build time.
const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

/** Custom event broadcast when the session is rejected by the gateway (401). */
export const UNAUTHORIZED_EVENT = 'rs:unauthorized';

/**
 * Single choke-point for an expired/invalid session: drop the dead token and
 * tell the app. AuthProvider listens for {@link UNAUTHORIZED_EVENT} and flips to
 * logged-out, which makes the protected layout redirect to /login. Centralising
 * this means every API caller is covered — not just the pages that happened to
 * wire up their own onError handler.
 */
function handleUnauthorized(): void {
  authToken.clear();
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
  }
}

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const token = authToken.get();
  const headers = new Headers(init?.headers);
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const res = await fetch(`${API_BASE}${path}`, { ...init, headers });
  if (res.status === 401) {
    handleUnauthorized();
  }
  return res;
}

/**
 * SWR-compatible fetcher. Throws on non-2xx so SWR surfaces errors correctly.
 */
export async function fetcher<T>(path: string): Promise<T> {
  const res = await apiFetch(path);
  if (!res.ok) {
    const error = new Error(`API ${res.status}`) as Error & { status: number };
    error.status = res.status;
    throw error;
  }
  return res.json() as Promise<T>;
}
