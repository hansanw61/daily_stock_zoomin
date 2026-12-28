import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from '../AuthContext';

const { getStatus, submitAccessRequest, logout, getGoogleLoginUrl, resetDashboardState } = vi.hoisted(() => ({
  getStatus: vi.fn(),
  submitAccessRequest: vi.fn(),
  logout: vi.fn(),
  getGoogleLoginUrl: vi.fn((redirect?: string) => `/api/v1/auth/google/login?redirect=${encodeURIComponent(redirect ?? '/')}`),
  resetDashboardState: vi.fn(),
}));

vi.mock('../../api/auth', () => ({
  authApi: {
    getStatus,
    submitAccessRequest,
    logout,
    getGoogleLoginUrl,
  },
}));

vi.mock('../../stores', () => ({
  useStockPoolStore: {
    getState: () => ({
      resetDashboardState,
    }),
  },
}));

const Probe = () => {
  const auth = useAuth();
  return (
    <div>
      <span data-testid="logged-in">{auth.loggedIn ? 'yes' : 'no'}</span>
      <span data-testid="is-admin">{auth.isAdmin ? 'yes' : 'no'}</span>
      <span data-testid="is-pending">{auth.isPending ? 'yes' : 'no'}</span>
      <span data-testid="note">{auth.user?.note ?? ''}</span>
      <button type="button" onClick={() => void auth.submitAccessRequest('hello')}>
        submit-note
      </button>
      <button type="button" onClick={() => void auth.logout()}>
        trigger-logout
      </button>
    </div>
  );
};

describe('AuthContext', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('derives isAdmin and isApproved for approved admin user', async () => {
    getStatus.mockResolvedValue({
      authEnabled: true,
      googleConfigured: true,
      loggedIn: true,
      user: {
        email: 'hans.anw61@gmail.com',
        name: 'Hans',
        role: 'admin',
        status: 'approved',
        note: 'Default admin',
        updatedAt: '',
      },
    });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );

    await waitFor(() => expect(screen.getByTestId('is-admin')).toHaveTextContent('yes'));
    expect(resetDashboardState).not.toHaveBeenCalled();
  });

  it('resets dashboard state for pending user and updates note on submit', async () => {
    getStatus.mockResolvedValue({
      authEnabled: true,
      googleConfigured: true,
      loggedIn: true,
      user: {
        email: 'guest@gmail.com',
        name: 'Guest',
        role: 'user',
        status: 'pending',
        note: '',
        updatedAt: '',
      },
    });
    submitAccessRequest.mockResolvedValue({
      ok: true,
      user: {
        email: 'guest@gmail.com',
        name: 'Guest',
        role: 'user',
        status: 'pending',
        note: 'hello',
        updatedAt: '',
      },
    });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );

    await waitFor(() => expect(screen.getByTestId('is-pending')).toHaveTextContent('yes'));
    expect(resetDashboardState).toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'submit-note' }));
    await waitFor(() => expect(screen.getByTestId('note')).toHaveTextContent('hello'));
  });

  it('refreshes status after logout', async () => {
    getStatus
      .mockResolvedValueOnce({
        authEnabled: true,
        googleConfigured: true,
        loggedIn: true,
        user: {
          email: 'hans.anw61@gmail.com',
          name: 'Hans',
          role: 'admin',
          status: 'approved',
          note: '',
          updatedAt: '',
        },
      })
      .mockResolvedValueOnce({
        authEnabled: true,
        googleConfigured: true,
        loggedIn: false,
        user: null,
      });
    logout.mockResolvedValue(undefined);

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>
    );

    await waitFor(() => expect(screen.getByTestId('logged-in')).toHaveTextContent('yes'));
    fireEvent.click(screen.getByRole('button', { name: 'trigger-logout' }));
    await waitFor(() => expect(screen.getByTestId('logged-in')).toHaveTextContent('no'));
  });
});
