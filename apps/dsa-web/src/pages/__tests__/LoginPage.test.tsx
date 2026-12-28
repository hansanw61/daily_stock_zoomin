import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import LoginPage from '../LoginPage';

const { useSearchParamsMock, useAuthMock } = vi.hoisted(() => ({
  useSearchParamsMock: vi.fn(),
  useAuthMock: vi.fn(),
}));

vi.mock('../../hooks', () => ({
  useAuth: () => useAuthMock(),
}));

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual<typeof import('react-router-dom')>('react-router-dom');
  return {
    ...actual,
    useSearchParams: () => useSearchParamsMock(),
  };
});

describe('LoginPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.setItem('dsa.uiLanguage', 'zh');
    useSearchParamsMock.mockReturnValue([new URLSearchParams('redirect=%2Fsettings')]);
  });

  it('prompts unauthenticated user to sign in with Google and triggers OAuth flow', () => {
    const startGoogleLogin = vi.fn();
    useAuthMock.mockReturnValue({
      googleConfigured: true,
      loggedIn: false,
      user: null,
      isPending: false,
      isRejectedOrDisabled: false,
      startGoogleLogin,
      submitAccessRequest: vi.fn(),
      refreshStatus: vi.fn(),
      logout: vi.fn(),
    });

    render(<LoginPage />);

    const btn = screen.getByRole('button', { name: '使用 Google 账号登录' });
    fireEvent.click(btn);
    expect(startGoogleLogin).toHaveBeenCalledWith('/settings');
  });

  it('shows pending approval state and allows submitting an access request note', async () => {
    const submitAccessRequest = vi.fn().mockResolvedValue({ success: true });
    const refreshStatus = vi.fn().mockResolvedValue(undefined);
    useAuthMock.mockReturnValue({
      googleConfigured: true,
      loggedIn: true,
      user: {
        email: 'newbie@gmail.com',
        name: 'Newbie',
        role: 'user',
        status: 'pending',
        note: '',
        updatedAt: '',
      },
      isPending: true,
      isRejectedOrDisabled: false,
      startGoogleLogin: vi.fn(),
      submitAccessRequest,
      refreshStatus,
      logout: vi.fn(),
    });

    render(<LoginPage />);

    expect(screen.getByText('申请审核中')).toBeInTheDocument();
    expect(screen.getByText('newbie@gmail.com')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('申请说明（选填）'), {
      target: { value: '我想测试台股分析' },
    });
    fireEvent.click(screen.getByRole('button', { name: '送出／更新申请说明' }));

    await waitFor(() => expect(submitAccessRequest).toHaveBeenCalledWith('我想测试台股分析'));
    expect(await screen.findByText('申请说明已更新，请等待管理员审核。')).toBeInTheDocument();
  });

  it('shows disabled message for rejected or disabled accounts', () => {
    useAuthMock.mockReturnValue({
      googleConfigured: true,
      loggedIn: true,
      user: {
        email: 'blocked@gmail.com',
        name: 'Blocked',
        role: 'user',
        status: 'disabled',
        note: '',
        updatedAt: '',
      },
      isPending: false,
      isRejectedOrDisabled: true,
      startGoogleLogin: vi.fn(),
      submitAccessRequest: vi.fn(),
      refreshStatus: vi.fn(),
      logout: vi.fn(),
    });

    render(<LoginPage />);

    expect(screen.getByText('账号尚未获准使用')).toBeInTheDocument();
    expect(screen.getByText('blocked@gmail.com')).toBeInTheDocument();
  });
});
