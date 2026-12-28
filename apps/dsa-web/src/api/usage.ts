import apiClient from './index';
import { toCamelCase } from './utils';

export type UsagePeriod = 'today' | 'month' | 'all';

export type UsageCallTypeBreakdown = {
  callType: string;
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
};

export type UsageModelBreakdown = {
  model: string;
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
  maxTotalTokens: number;
};

export type UsageUserBreakdown = {
  userEmail: string | null;
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
};

export type UsageTrendPoint = {
  date: string;
  calls: number;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
};

export type UsageCallRecord = {
  id: number;
  calledAt: string;
  callType: string;
  model: string;
  stockCode?: string | null;
  userEmail?: string | null;
  promptTokens: number;
  completionTokens: number;
  totalTokens: number;
};

export type UsageDashboard = {
  period: UsagePeriod;
  fromDate: string;
  toDate: string;
  totalCalls: number;
  totalPromptTokens: number;
  totalCompletionTokens: number;
  totalTokens: number;
  byCallType: UsageCallTypeBreakdown[];
  byModel: UsageModelBreakdown[];
  byUser: UsageUserBreakdown[];
  trends: UsageTrendPoint[];
  recentCalls: UsageCallRecord[];
};

export type UsageDashboardParams = {
  period?: UsagePeriod;
  limit?: number;
  userEmail?: string;
  model?: string;
  callType?: string;
};

export const usageApi = {
  getDashboard: async (params: UsageDashboardParams = {}): Promise<UsageDashboard> => {
    const query: Record<string, string | number> = {
      period: params.period ?? 'month',
      limit: params.limit ?? 50,
    };
    if (params.userEmail) {
      query.user_email = params.userEmail;
    }
    if (params.model) {
      query.model = params.model;
    }
    if (params.callType) {
      query.call_type = params.callType;
    }

    const response = await apiClient.get<Record<string, unknown>>('/api/v1/usage/dashboard', {
      params: query,
    });

    const parsed = toCamelCase<Partial<UsageDashboard>>(response.data);
    return {
      period: parsed.period ?? 'month',
      fromDate: parsed.fromDate ?? '',
      toDate: parsed.toDate ?? '',
      totalCalls: parsed.totalCalls ?? 0,
      totalPromptTokens: parsed.totalPromptTokens ?? 0,
      totalCompletionTokens: parsed.totalCompletionTokens ?? 0,
      totalTokens: parsed.totalTokens ?? 0,
      byCallType: parsed.byCallType ?? [],
      byModel: parsed.byModel ?? [],
      byUser: parsed.byUser ?? [],
      trends: parsed.trends ?? [],
      recentCalls: parsed.recentCalls ?? [],
    };
  },
};
