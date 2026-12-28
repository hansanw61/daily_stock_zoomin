import type React from 'react';
import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react';
import { getParsedApiError, type ParsedApiError } from '../api/error';
import { authApi, type AuthUser } from '../api/auth';
import { useStockPoolStore } from '../stores';

type AuthContextValue = {
  authEnabled: boolean;
  googleConfigured: boolean;
  loggedIn: boolean;
  user: AuthUser | null;
  isAdmin: boolean;
  isApproved: boolean;
  isPending: boolean;
  isRejectedOrDisabled: boolean;
  isLoading: boolean;
  loadError: ParsedApiError | null;
  startGoogleLogin: (redirect?: string) => void;
  submitAccessRequest: (note: string) => Promise<{ success: boolean; error?: ParsedApiError }>;
  logout: () => Promise<void>;
  refreshStatus: () => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: React.ReactNode }) {
  const [authEnabled, setAuthEnabled] = useState(false);
  const [googleConfigured, setGoogleConfigured] = useState(false);
  const [loggedIn, setLoggedIn] = useState(false);
  const [user, setUser] = useState<AuthUser | null>(null);
  const [isLoading, setIsLoading] = useState(true);
  const [loadError, setLoadError] = useState<ParsedApiError | null>(null);
  const mountedRef = useRef(true);
  const statusRequestIdRef = useRef(0);
  const logoutPromiseRef = useRef<Promise<void> | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      statusRequestIdRef.current += 1;
    };
  }, []);

  const fetchStatus = useCallback(async () => {
    const requestId = statusRequestIdRef.current + 1;
    statusRequestIdRef.current = requestId;
    const isLatestRequest = () => mountedRef.current && statusRequestIdRef.current === requestId;
    setIsLoading(true);
    setLoadError(null);
    try {
      const status = await authApi.getStatus();
      if (!isLatestRequest()) return;
      setAuthEnabled(status.authEnabled);
      setGoogleConfigured(status.googleConfigured ?? false);
      setLoggedIn(status.loggedIn);
      setUser(status.user ?? null);
      const isUserApproved = status.loggedIn && status.user?.status === 'approved';
      if (status.authEnabled && !isUserApproved) {
        useStockPoolStore.getState().resetDashboardState();
      }
    } catch (err) {
      if (!isLatestRequest()) return;
      setLoadError(getParsedApiError(err));
      setAuthEnabled(false);
      setGoogleConfigured(false);
      setLoggedIn(false);
      setUser(null);
      useStockPoolStore.getState().resetDashboardState();
    } finally {
      if (isLatestRequest()) {
        setIsLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void fetchStatus();
  }, [fetchStatus]);

  const startGoogleLogin = useCallback((redirect = '/') => {
    const url = authApi.getGoogleLoginUrl(redirect);
    window.location.assign(url);
  }, []);

  const submitAccessRequest = useCallback(
    async (note: string): Promise<{ success: boolean; error?: ParsedApiError }> => {
      try {
        const result = await authApi.submitAccessRequest(note);
        if (mountedRef.current && result?.user) {
          setUser(result.user);
        }
        return { success: true };
      } catch (err: unknown) {
        return { success: false, error: getParsedApiError(err) };
      }
    },
    []
  );

  const logout = useCallback(async () => {
    if (logoutPromiseRef.current) {
      return logoutPromiseRef.current;
    }
    const pending = (async () => {
      let logoutError: unknown = null;
      try {
        try {
          await authApi.logout();
        } catch (err) {
          logoutError = err;
        } finally {
          if (mountedRef.current) {
            await fetchStatus();
          }
        }

        if (logoutError && getParsedApiError(logoutError).status !== 401) {
          throw logoutError;
        }
      } finally {
        logoutPromiseRef.current = null;
      }
    })();
    logoutPromiseRef.current = pending;
    return pending;
  }, [fetchStatus]);

  const isApproved = loggedIn && user?.status === 'approved';
  const isAdmin = isApproved && user?.role === 'admin';
  const isPending = loggedIn && user?.status === 'pending';
  const isRejectedOrDisabled =
    loggedIn && (user?.status === 'rejected' || user?.status === 'disabled');

  return (
    <AuthContext.Provider
      value={{
        authEnabled,
        googleConfigured,
        loggedIn,
        user,
        isAdmin,
        isApproved,
        isPending,
        isRejectedOrDisabled,
        isLoading,
        loadError,
        startGoogleLogin,
        submitAccessRequest,
        logout,
        refreshStatus: fetchStatus,
      }}
    >
      {children}
    </AuthContext.Provider>
  );
}

// eslint-disable-next-line react-refresh/only-export-components -- useAuth is a hook, co-located for context access
export function useAuth(): AuthContextValue {
  const ctx = useContext(AuthContext);
  if (!ctx) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return ctx;
}
