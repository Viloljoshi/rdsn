'use client';

import { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { authToken } from '@/lib/auth-token';

interface AuthContextValue {
  isAuthenticated: boolean;
  isReady: boolean;
  login: (token: string) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(false);
  const [isReady, setIsReady] = useState(false);

  useEffect(() => {
    setIsAuthenticated(authToken.get() !== null);
    setIsReady(true);
  }, []);

  const login = useCallback((token: string) => {
    authToken.set(token);
    setIsAuthenticated(true);
  }, []);

  const logout = useCallback(() => {
    authToken.clear();
    setIsAuthenticated(false);
  }, []);

  return (
    <AuthContext.Provider value={{ isAuthenticated, isReady, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used within AuthProvider');
  return ctx;
}
