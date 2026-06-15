'use client';

import { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { authToken } from '@/lib/auth-token';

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

function _decodeClaims(token: string): Claims {
  try {
    // JWTs use base64url (RFC 4648 §5): replace - with + and _ with / before atob()
    const b64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const payload = JSON.parse(atob(b64));
    return {
      role: typeof payload.role === 'string' ? payload.role : null,
      username: typeof payload.sub === 'string' ? payload.sub : null,
      permissions: Array.isArray(payload.permissions) ? payload.permissions : [],
    };
  } catch {
    return { role: null, username: null, permissions: [] };
  }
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

  useEffect(() => {
    const token = authToken.get();
    setIsAuthenticated(token !== null);
    apply(token !== null ? _decodeClaims(token) : { role: null, username: null, permissions: [] });
    setIsReady(true);
  }, []);

  const login = useCallback((token: string) => {
    authToken.set(token);
    setIsAuthenticated(true);
    apply(_decodeClaims(token));
  }, []);

  const logout = useCallback(() => {
    authToken.clear();
    setIsAuthenticated(false);
    apply({ role: null, username: null, permissions: [] });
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
