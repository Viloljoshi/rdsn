/**
 * API client — wraps fetch to attach the Bearer token and base URL.
 *
 * All dashboard components call apiFetch() rather than fetch() directly so
 * the token attachment and base URL are centralised in one place.
 */

import { authToken } from './auth-token';

export async function apiFetch(
  path: string,
  init: RequestInit = {},
): Promise<Response> {
  // Read at call time so tests can override process.env before calling
  const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';
  const token = authToken.get();
  const headers: Record<string, string> = {
    ...(init.headers as Record<string, string> | undefined),
  };
  if (token) {
    headers['Authorization'] = `Bearer ${token}`;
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
