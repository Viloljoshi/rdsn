/**
 * API client — wraps fetch to attach the Bearer token and base URL.
 *
 * All dashboard components call apiFetch() rather than fetch() directly so
 * the token attachment and base URL are centralised in one place.
 */

import { authToken } from './auth-token';

// Read at module level — NEXT_PUBLIC_* vars are baked in at build time.
const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const token = authToken.get();
  const headers = new Headers(init?.headers);
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  return fetch(`${API_BASE}${path}`, { ...init, headers });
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
