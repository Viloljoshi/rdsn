'use client';

import { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { authToken } from '@/lib/auth-token';
import { UNAUTHORIZED_EVENT } from '@/lib/api-client';

interface AuthContextValue {
  isAuthenticated: boolean;
  isReady: boolean;
  role: string | null;
  username: string | null;
  permissions: string[];
  /** True if the user may perform the given action (admin has every permission). */
  can: (scope: string) => boolean;
  login: (token: string) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

interface Claims {
  role: string | null;
  username: string | null;
  permissions: string[];
}

function _decodePayload(token: string): Record<string, unknown> {
  // JWTs use base64url (RFC 4648 §5): replace - with + and _ with / before atob()
  const b64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
  return JSON.parse(atob(b64));
}

function _decodeClaims(token: string): Claims {
  try {
    const payload = _decodePayload(token);
    return {
      role: typeof payload.role === 'string' ? payload.role : null,
      username: typeof payload.sub === 'string' ? payload.sub : null,
      permissions: Array.isArray(payload.permissions) ? payload.permissions : [],
    };
  } catch {
    return { role: null, username: null, permissions: [] };
  }
}

/** Token expiry in ms since epoch, or null if there is no usable `exp` claim. */
function _expiryMs(token: string): number | null {
  try {
    const exp = _decodePayload(token).exp;
    return typeof exp === 'number' ? exp * 1000 : null;
  } catch {
    return null;
  }
}

/** A token is usable only if it parses AND has not passed its `exp`. An
 *  unparseable token is treated as expired so we never trust garbage. */
function _isUsable(token: string): boolean {
  try {
    _decodePayload(token);
  } catch {
    return false;
  }
  const expMs = _expiryMs(token);
  return expMs === null || Date.now() < expMs;
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isReady, setIsReady] = useState(false);
  const [role, setRole] = useState<string | null>(null);
  const [username, setUsername] = useState<string | null>(null);
  const [permissions, setPermissions] = useState<string[]>([]);

  function apply(claims: Claims) {
    setRole(claims.role);
    setUsername(claims.username);
    setPermissions(claims.permissions);
  }

  const logout = useCallback(() => {
    authToken.clear();
    setIsAuthenticated(false);
    apply({ role: null, username: null, permissions: [] });
  }, []);

  // Initial load: only an unexpired, parseable token counts as authenticated.
  // An expired token left in localStorage must NOT keep us "logged in" — that is
  // what made a stale tab survive a refresh while every API call 401'd.
  useEffect(() => {
    const token = authToken.get();
    if (token && _isUsable(token)) {
      setIsAuthenticated(true);
      apply(_decodeClaims(token));
    } else {
      if (token) authToken.clear();
      setIsAuthenticated(false);
    }
    setIsReady(true);
  }, []);

  // Reactive: a 401 from any API call (api-client broadcasts UNAUTHORIZED_EVENT)
  // ends the session everywhere, so no page needs its own 401 handler to recover.
  useEffect(() => {
    const onUnauthorized = () => logout();
    window.addEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
    // Cross-tab: signing out (or in) in one tab updates the others.
    const onStorage = (e: StorageEvent) => {
      if (e.key === 'rs_token' && !authToken.get()) logout();
    };
    window.addEventListener('storage', onStorage);
    return () => {
      window.removeEventListener(UNAUTHORIZED_EVENT, onUnauthorized);
      window.removeEventListener('storage', onStorage);
    };
  }, [logout]);

  // Proactive: end the session the moment the token expires, even on an idle tab
  // with no in-flight requests — so a long-open page redirects to /login instead
  // of silently breaking on the next request.
  useEffect(() => {
    if (!isAuthenticated) return;
    const token = authToken.get();
    const expMs = token ? _expiryMs(token) : null;
    if (expMs === null) return;
    const delay = expMs - Date.now();
    if (delay <= 0) { logout(); return; }
    const id = setTimeout(logout, delay);
    return () => clearTimeout(id);
  }, [isAuthenticated, logout]);

  const login = useCallback((token: string) => {
    authToken.set(token);
    setIsAuthenticated(true);
    apply(_decodeClaims(token));
  }, []);

  const can = useCallback(
    (scope: string) => role === 'admin' || permissions.includes(scope),
    [role, permissions],
  );

  return (
    <AuthContext.Provider value={{ isAuthenticated, isReady, role, username, permissions, can, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
