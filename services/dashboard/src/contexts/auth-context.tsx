'use client';

import { createContext, useContext, useState, useCallback, useEffect } from 'react';
import { authToken } from '@/lib/auth-token';

interface AuthContextValue {
  isAuthenticated: boolean;
  login: (token: string) => void;
  logout: () => void;
}

const AuthContext = createContext<AuthContextValue>({
  isAuthenticated: false,
  login: () => {},
  logout: () => {},
});

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [isAuthenticated, setIsAuthenticated] = useState(false);

  useEffect(() => {
    setIsAuthenticated(authToken.get() !== null);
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
    <AuthContext.Provider value={{ isAuthenticated, login, logout }}>
      {children}
    </AuthContext.Provider>
  );
}

export function useAuth() {
  return useContext(AuthContext);
}
