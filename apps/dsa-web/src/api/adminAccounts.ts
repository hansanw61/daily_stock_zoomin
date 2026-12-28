import apiClient from './index';
import type { AuthUser, AuthUserRole, AuthUserStatus } from './auth';

export type AccountCounts = {
  total: number;
  pending: number;
  approved: number;
  rejected: number;
  disabled: number;
  admins: number;
};

export type AdminAccountsResponse = {
  accounts: AuthUser[];
  counts: AccountCounts;
  filePath: string;
  account?: AuthUser;
  updatedCount?: number;
};

export type RawAccountsResponse = {
  content: string;
  version: string;
  filePath: string;
};

export type RawAccountsUpdateResponse = {
  version: string;
  accounts: AuthUser[];
  counts: AccountCounts;
  filePath: string;
};

export type BatchDecisionAction = 'approve' | 'reject' | 'disable';

export const adminAccountsApi = {
  async list(): Promise<AdminAccountsResponse> {
    const { data } = await apiClient.get<AdminAccountsResponse>('/api/v1/admin/accounts');
    return data;
  },

  async upsert(payload: {
    email: string;
    role: AuthUserRole;
    status: AuthUserStatus;
    name?: string;
    note?: string;
  }): Promise<AdminAccountsResponse> {
    const { data } = await apiClient.post<AdminAccountsResponse>('/api/v1/admin/accounts', payload);
    return data;
  },

  async batchDecision(emails: string[], action: BatchDecisionAction): Promise<AdminAccountsResponse> {
    const { data } = await apiClient.post<AdminAccountsResponse>('/api/v1/admin/accounts/batch-decision', {
      emails,
      action,
    });
    return data;
  },

  async patch(
    email: string,
    payload: {
      role?: AuthUserRole;
      status?: AuthUserStatus;
      name?: string;
      note?: string;
    }
  ): Promise<AdminAccountsResponse> {
    const { data } = await apiClient.patch<AdminAccountsResponse>(
      `/api/v1/admin/accounts/${encodeURIComponent(email)}`,
      payload
    );
    return data;
  },

  async remove(email: string): Promise<AdminAccountsResponse> {
    const { data } = await apiClient.delete<AdminAccountsResponse>(
      `/api/v1/admin/accounts/${encodeURIComponent(email)}`
    );
    return data;
  },

  async getRaw(): Promise<RawAccountsResponse> {
    const { data } = await apiClient.get<RawAccountsResponse>('/api/v1/admin/accounts/raw');
    return data;
  },

  async saveRaw(content: string, version?: string): Promise<RawAccountsUpdateResponse> {
    const { data } = await apiClient.put<RawAccountsUpdateResponse>('/api/v1/admin/accounts/raw', {
      content,
      version,
    });
    return data;
  },
};
