'use client';

import { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { authToken } from '@/lib/auth-token';

interface AuthContextValue {
  isAuthenticated: boolean;
  isReady: boolean;
  role: string | null;
  login: (token: string) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

function _decodeRole(token: string): string | null {
  try {
    // JWTs use base64url (RFC 4648 §5): replace - with + and _ with / before atob()
    const b64 = token.split('.')[1].replace(/-/g, '+').replace(/_/g, '/');
    const payload = JSON.parse(atob(b64));
    return typeof payload.role === 'string' ? payload.role : null;
  } catch {
    return null;
  }
}

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isReady, setIsReady] = useState(false);
  const [role, setRole] = useState<string | null>(null);

  useEffect(() => {
    const token = authToken.get();
    setIsAuthenticated(token !== null);
    setRole(token !== null ? _decodeRole(token) : null);
    setIsReady(true);
  }, []);

  const login = useCallback((token: string) => {
    authToken.set(token);
    setIsAuthenticated(true);
    setRole(_decodeRole(token));
  }, []);

  const logout = useCallback(() => {
    authToken.clear();
    setIsAuthenticated(false);
    setRole(null);
  }, []);

  return (
    <AuthContext.Provider value={{ isAuthenticated, isReady, role, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
