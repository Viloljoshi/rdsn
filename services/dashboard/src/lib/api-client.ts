import { authToken } from './auth-token';

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export async function apiFetch(path: string, init?: RequestInit): Promise<Response> {
  const token = authToken.get();
  const headers = new Headers(init?.headers);
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  return fetch(`${API_BASE}${path}`, { ...init, headers });
}

interface FetcherError extends Error {
  status?: number;
}

export async function fetcher<T>(path: string): Promise<T> {
  const res = await apiFetch(path);
  if (!res.ok) {
    const err: FetcherError = new Error(`API error ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json() as Promise<T>;
}
