import { API_BASE_URL } from '../utils/constants';
import apiClient from './index';

export type AuthUserRole = 'admin' | 'user';
export type AuthUserStatus = 'approved' | 'pending' | 'rejected' | 'disabled';

export type AuthUser = {
  email: string;
  name: string;
  role: AuthUserRole;
  status: AuthUserStatus;
  note: string;
  updatedAt: string;
};

export type AuthStatusResponse = {
  authEnabled: boolean;
  googleConfigured: boolean;
  loggedIn: boolean;
  user: AuthUser | null;
};

export type RequestAccessResponse = {
  ok: boolean;
  user: AuthUser;
};

export const authApi = {
  async getStatus(): Promise<AuthStatusResponse> {
    const { data } = await apiClient.get<AuthStatusResponse>('/api/v1/auth/status');
    return data;
  },

  getGoogleLoginUrl(redirect = '/'): string {
    const encoded = encodeURIComponent(redirect || '/');
    return `${API_BASE_URL}/api/v1/auth/google/login?redirect=${encoded}`;
  },

  async submitAccessRequest(note: string): Promise<RequestAccessResponse> {
    const { data } = await apiClient.post<RequestAccessRequest>('/api/v1/auth/request-access', {
      note,
    });
    return data;
  },

  async logout(): Promise<void> {
    await apiClient.post('/api/v1/auth/logout');
  },
};

type RequestAccessRequest = RequestAccessResponse;
