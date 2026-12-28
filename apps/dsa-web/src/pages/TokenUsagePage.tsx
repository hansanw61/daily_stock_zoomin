import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Clock3,
  Cpu,
  Database,
  Gauge,
  RefreshCw,
  RotateCcw,
  Users,
} from 'lucide-react';
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  usageApi,
  type UsageDashboard,
  type UsageModelBreakdown,
  type UsagePeriod,
} from '../api/usage';
import type { ParsedApiError } from '../api/error';
import { ApiErrorAlert, AppPage, Card, EmptyState, PageHeader, StatCard } from '../components/common';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { UiLanguage, UiTextKey, UiTextParams } from '../i18n/uiText';
import { cn } from '../utils/cn';

type Translate = (key: UiTextKey, params?: UiTextParams) => string;

const PERIOD_OPTIONS: UsagePeriod[] = ['today', 'month', 'all'];
const SYSTEM_USER_FILTER = '__system__';

const PERIOD_LABEL_KEYS: Record<UsagePeriod, UiTextKey> = {
  today: 'usage.period.today',
  month: 'usage.period.month',
  all: 'usage.period.all',
};

const CALL_TYPE_LABEL_KEYS: Record<string, UiTextKey> = {
  analysis: 'usage.callType.analysis',
  agent: 'usage.callType.agent',
  agent_analysis: 'usage.callType.agentAnalysis',
  market_review: 'usage.callType.marketReview',
  screening: 'usage.callType.screening',
  vision: 'usage.callType.vision',
};

function getLocale(language: UiLanguage): string {
  return language === 'en' ? 'en-US' : 'zh-CN';
}

function formatNumber(value: number | null | undefined, language: UiLanguage): string {
  return new Intl.NumberFormat(getLocale(language)).format(value ?? 0);
}

function formatDateTime(value: string, language: UiLanguage): string {
  if (!value) {
    return '-';
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return new Intl.DateTimeFormat(getLocale(language), {
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date);
}

function getCallTypeLabel(callType: string, t: Translate): string {
  const key = CALL_TYPE_LABEL_KEYS[callType];
  return key ? t(key) : t('usage.callType.unknown', { type: callType || '-' });
}

function buildParsedError(error: unknown, t: Translate): ParsedApiError {
  if (error && typeof error === 'object' && 'parsedError' in error) {
    const parsedError = (error as { parsedError?: ParsedApiError }).parsedError;
    if (parsedError) {
      return parsedError;
    }
  }

  const message = error instanceof Error ? error.message : t('usage.error.message');
  return {
    title: t('usage.error.title'),
    message,
    rawMessage: message,
    category: 'http_error',
  };
}

const ModelUsageCard: React.FC<{ model: UsageModelBreakdown; language: UiLanguage; t: Translate }> = ({
  model,
  language,
  t,
}) => {
  return (
    <Card padding="sm" className="rounded-lg">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0">
          <h3 className="truncate text-base font-semibold text-foreground">{model.model}</h3>
          <p className="mt-1 text-xs text-secondary-text">
            {t('usage.calls', { count: formatNumber(model.calls, language) })}
          </p>
        </div>
        <span className="rounded-full border border-cyan/20 bg-cyan/10 px-2 py-1 text-xs text-cyan">
          {formatNumber(model.totalTokens, language)} tokens
        </span>
      </div>
      <div className="mt-4 grid grid-cols-3 gap-3 text-sm">
        <div>
          <p className="text-xs text-secondary-text">Prompt</p>
          <p className="mt-1 font-medium text-foreground">{formatNumber(model.promptTokens, language)}</p>
        </div>
        <div>
          <p className="text-xs text-secondary-text">Completion</p>
          <p className="mt-1 font-medium text-foreground">{formatNumber(model.completionTokens, language)}</p>
        </div>
        <div>
          <p className="text-xs text-secondary-text">{t('usage.maxSingleCall')}</p>
          <p className="mt-1 font-medium text-foreground">{formatNumber(model.maxTotalTokens, language)}</p>
        </div>
      </div>
    </Card>
  );
};

const TokenUsagePage: React.FC = () => {
  const { language, t } = useUiLanguage();
  const [period, setPeriod] = useState<UsagePeriod>('month');
  const [userFilter, setUserFilter] = useState('');
  const [modelFilter, setModelFilter] = useState('');
  const [callTypeFilter, setCallTypeFilter] = useState('');
  const [dashboard, setDashboard] = useState<UsageDashboard | null>(null);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [loading, setLoading] = useState(true);
  const requestSeqRef = useRef(0);

  const loadDashboard = useCallback(async () => {
    const requestSeq = requestSeqRef.current + 1;
    requestSeqRef.current = requestSeq;
    setLoading(true);
    setError(null);
    try {
      const data = await usageApi.getDashboard({
        period,
        limit: 50,
        userEmail: userFilter || undefined,
        model: modelFilter || undefined,
        callType: callTypeFilter || undefined,
      });
      if (requestSeq !== requestSeqRef.current) {
        return;
      }
      setDashboard(data);
    } catch (err) {
      if (requestSeq !== requestSeqRef.current) {
        return;
      }
      setError(buildParsedError(err, t));
    } finally {
      if (requestSeq === requestSeqRef.current) {
        setLoading(false);
      }
    }
  }, [period, userFilter, modelFilter, callTypeFilter, t]);

  useEffect(() => {
    void loadDashboard();
    return () => {
      requestSeqRef.current += 1;
    };
  }, [loadDashboard]);

  const largestCallTypeTotal = useMemo(() => {
    return Math.max(...(dashboard?.byCallType.map((item) => item.totalTokens) ?? [0]), 1);
  }, [dashboard]);

  const hasFilters = Boolean(userFilter || modelFilter || callTypeFilter);

  const resetFilters = () => {
    setUserFilter('');
    setModelFilter('');
    setCallTypeFilter('');
  };

  return (
    <AppPage>
      <div className="space-y-5">
        <PageHeader
          eyebrow={t('usage.eyebrow')}
          title={t('usage.title')}
          description={t('usage.description')}
          actions={(
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-xl border border-border/70 bg-card/70 p-1">
                {PERIOD_OPTIONS.map((option) => (
                  <button
                    key={option}
                    type="button"
                    onClick={() => setPeriod(option)}
                    className={cn(
                      'rounded-lg px-3 py-1.5 text-sm transition-colors',
                      period === option
                        ? 'bg-cyan text-background shadow-soft-card'
                        : 'text-secondary-text hover:bg-hover hover:text-foreground'
                    )}
                  >
                    {t(PERIOD_LABEL_KEYS[option])}
                  </button>
                ))}
              </div>
              <button
                type="button"
                className="btn-secondary inline-flex items-center gap-2"
                onClick={() => void loadDashboard()}
                disabled={loading}
              >
                <RefreshCw className={cn('h-4 w-4', loading ? 'animate-spin' : '')} />
                {t('usage.refresh')}
              </button>
            </div>
          )}
        />

        {error ? (
          <ApiErrorAlert error={error} actionLabel={t('common.retry')} onAction={() => void loadDashboard()} />
        ) : null}

        {loading && !dashboard ? (
          <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
            {Array.from({ length: 4 }).map((_, index) => (
              <div key={index} className="h-28 animate-pulse rounded-2xl border border-border/70 bg-card/60" />
            ))}
          </div>
        ) : null}

        {dashboard ? (
          <>
            <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
              <StatCard
                label={t('usage.totalTokens')}
                value={formatNumber(dashboard.totalTokens, language)}
                hint={t('usage.dateRange', { from: dashboard.fromDate, to: dashboard.toDate })}
                icon={<Database className="h-5 w-5" />}
                tone="primary"
              />
              <StatCard
                label={t('usage.totalCalls')}
                value={formatNumber(dashboard.totalCalls, language)}
                hint={t('usage.totalCallsHint')}
                icon={<Activity className="h-5 w-5" />}
              />
              <StatCard
                label={t('usage.promptTokens')}
                value={formatNumber(dashboard.totalPromptTokens, language)}
                hint={t('usage.promptTokensHint')}
                icon={<Cpu className="h-5 w-5" />}
              />
              <StatCard
                label={t('usage.completionTokens')}
                value={formatNumber(dashboard.totalCompletionTokens, language)}
                hint={t('usage.completionTokensHint')}
                icon={<Gauge className="h-5 w-5" />}
              />
            </div>

            {dashboard.totalCalls === 0 ? (
              <EmptyState title={t('usage.emptyTitle')} description={t('usage.emptyDescription')} />
            ) : (
              <>
                <section className="space-y-4">
                  <h2 className="text-lg font-semibold text-foreground">{t('usage.trendsTitle')}</h2>
                  {dashboard.trends.length === 0 ? (
                    <Card className="rounded-2xl">
                      <p className="text-sm text-secondary-text">{t('usage.trendsEmpty')}</p>
                    </Card>
                  ) : (
                    <div className="grid gap-5 xl:grid-cols-2">
                      <Card title={t('usage.trendsTokens')} className="rounded-2xl">
                        <div className="h-64 w-full min-w-0">
                          <ResponsiveContainer width="100%" height={256} minWidth={200}>
                            <AreaChart data={dashboard.trends}>
                              <CartesianGrid strokeDasharray="3 3" opacity={0.25} />
                              <XAxis dataKey="date" tick={{ fontSize: 12 }} />
                              <YAxis tick={{ fontSize: 12 }} />
                              <Tooltip />
                              <Legend />
                              <Area
                                type="monotone"
                                dataKey="promptTokens"
                                name="Prompt"
                                stackId="1"
                                stroke="#06b6d4"
                                fill="#06b6d4"
                                fillOpacity={0.3}
                              />
                              <Area
                                type="monotone"
                                dataKey="completionTokens"
                                name="Completion"
                                stackId="1"
                                stroke="#10b981"
                                fill="#10b981"
                                fillOpacity={0.3}
                              />
                            </AreaChart>
                          </ResponsiveContainer>
                        </div>
                      </Card>

                      <Card title={t('usage.trendsCalls')} className="rounded-2xl">
                        <div className="h-64 w-full min-w-0">
                          <ResponsiveContainer width="100%" height={256} minWidth={200}>
                            <BarChart data={dashboard.trends}>
                              <CartesianGrid strokeDasharray="3 3" opacity={0.25} />
                              <XAxis dataKey="date" tick={{ fontSize: 12 }} />
                              <YAxis allowDecimals={false} tick={{ fontSize: 12 }} />
                              <Tooltip />
                              <Bar dataKey="calls" name={t('usage.totalCalls')} fill="#3b82f6" radius={[6, 6, 0, 0]} />
                            </BarChart>
                          </ResponsiveContainer>
                        </div>
                      </Card>
                    </div>
                  )}
                </section>

                <div className="grid gap-5 xl:grid-cols-[minmax(0,1.25fr)_minmax(360px,0.75fr)]">
                  <section className="space-y-4">
                    <div>
                      <h2 className="text-lg font-semibold text-foreground">{t('usage.modelUsage')}</h2>
                      <p className="mt-1 text-sm text-secondary-text">{t('usage.modelUsageDescription')}</p>
                    </div>
                    <div className="grid gap-4">
                      {dashboard.byModel.map((model) => (
                        <ModelUsageCard key={model.model} model={model} language={language} t={t} />
                      ))}
                    </div>
                  </section>

                  <section className="space-y-4">
                    <Card title={t('usage.callTypeTitle')} subtitle={t('usage.breakdown')} className="rounded-lg">
                      <div className="space-y-4">
                        {dashboard.byCallType.map((item) => (
                          <div key={item.callType}>
                            <div className="flex items-center justify-between gap-3 text-sm">
                              <span className="font-medium text-foreground">{getCallTypeLabel(item.callType, t)}</span>
                              <span className="text-secondary-text">{formatNumber(item.totalTokens, language)} tokens</span>
                            </div>
                            <div className="mt-2 h-2 overflow-hidden rounded-full bg-border/70">
                              <div
                                className="h-full rounded-full bg-cyan"
                                style={{ width: `${Math.max(4, (item.totalTokens / largestCallTypeTotal) * 100)}%` }}
                              />
                            </div>
                            <p className="mt-1 text-xs text-secondary-text">
                              {t('usage.callTypeDetail', {
                                calls: formatNumber(item.calls, language),
                                prompt: formatNumber(item.promptTokens, language),
                                completion: formatNumber(item.completionTokens, language),
                              })}
                            </p>
                          </div>
                        ))}
                      </div>
                    </Card>

                    {dashboard.byUser.length > 0 ? (
                      <Card className="rounded-lg">
                        <div className="mb-3 flex items-start justify-between gap-2">
                          <div>
                            <span className="label-uppercase">{t('usage.byUserDescription')}</span>
                            <h3 className="mt-1 text-lg font-semibold text-foreground">{t('usage.byUserTitle')}</h3>
                          </div>
                          <Users className="h-4 w-4 shrink-0 text-secondary-text" />
                        </div>
                        <div className="space-y-2">
                          {dashboard.byUser.map((entry) => {
                            const filterValue = entry.userEmail || SYSTEM_USER_FILTER;
                            const label = entry.userEmail || t('usage.systemUser');
                            const isActive = userFilter === filterValue;
                            return (
                              <button
                                key={filterValue}
                                type="button"
                                onClick={() => setUserFilter(isActive ? '' : filterValue)}
                                className={cn(
                                  'flex w-full items-center justify-between rounded-xl border px-3 py-2 text-left text-sm transition-colors',
                                  isActive
                                    ? 'border-cyan bg-cyan/10 text-foreground'
                                    : 'border-border/60 bg-background/40 text-foreground hover:bg-hover/60'
                                )}
                              >
                                <div className="min-w-0">
                                  <p className="truncate font-medium">{label}</p>
                                  <p className="text-xs text-secondary-text">
                                    {t('usage.calls', { count: formatNumber(entry.calls, language) })}
                                  </p>
                                </div>
                                <span className="ml-2 whitespace-nowrap text-xs font-medium text-cyan">
                                  {formatNumber(entry.totalTokens, language)} tokens
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      </Card>
                    ) : null}
                  </section>
                </div>
              </>
            )}

            <section className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                  <h2 className="text-lg font-semibold text-foreground">{t('usage.recentCalls')}</h2>
                  <p className="mt-1 text-sm text-secondary-text">{t('usage.recentCallsDescription')}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <select
                    aria-label={t('usage.filter.user')}
                    value={userFilter}
                    onChange={(e) => setUserFilter(e.target.value)}
                    className="rounded-lg border border-border/70 bg-card px-2.5 py-1.5 text-xs text-foreground"
                  >
                    <option value="">{t('usage.filter.user')}</option>
                    {dashboard.byUser.map((entry) => {
                      const val = entry.userEmail || SYSTEM_USER_FILTER;
                      return (
                        <option key={val} value={val}>
                          {entry.userEmail || t('usage.systemUser')}
                        </option>
                      );
                    })}
                  </select>
                  <select
                    aria-label={t('usage.filter.model')}
                    value={modelFilter}
                    onChange={(e) => setModelFilter(e.target.value)}
                    className="rounded-lg border border-border/70 bg-card px-2.5 py-1.5 text-xs text-foreground"
                  >
                    <option value="">{t('usage.filter.model')}</option>
                    {dashboard.byModel.map((m) => (
                      <option key={m.model} value={m.model}>
                        {m.model}
                      </option>
                    ))}
                  </select>
                  <select
                    aria-label={t('usage.filter.callType')}
                    value={callTypeFilter}
                    onChange={(e) => setCallTypeFilter(e.target.value)}
                    className="rounded-lg border border-border/70 bg-card px-2.5 py-1.5 text-xs text-foreground"
                  >
                    <option value="">{t('usage.filter.callType')}</option>
                    {dashboard.byCallType.map((c) => (
                      <option key={c.callType} value={c.callType}>
                        {getCallTypeLabel(c.callType, t)}
                      </option>
                    ))}
                  </select>
                  {hasFilters ? (
                    <button
                      type="button"
                      onClick={resetFilters}
                      className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-card px-2.5 py-1.5 text-xs text-secondary-text hover:bg-hover hover:text-foreground"
                    >
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>{t('usage.filter.reset')}</span>
                    </button>
                  ) : null}
                  <Clock3 className="h-5 w-5 text-secondary-text" />
                </div>
              </div>
              <div className="overflow-hidden rounded-2xl border border-border/70 bg-card/75 shadow-soft-card">
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-border/70 text-sm">
                    <thead className="bg-surface-2/70 text-left text-xs uppercase tracking-[0.16em] text-secondary-text">
                      <tr>
                        <th className="px-4 py-3 font-medium">{t('usage.table.time')}</th>
                        <th className="px-4 py-3 font-medium">{t('usage.table.user')}</th>
                        <th className="px-4 py-3 font-medium">{t('usage.table.type')}</th>
                        <th className="px-4 py-3 font-medium">{t('usage.table.model')}</th>
                        <th className="px-4 py-3 text-right font-medium">Prompt</th>
                        <th className="px-4 py-3 text-right font-medium">Completion</th>
                        <th className="px-4 py-3 text-right font-medium">Total</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {dashboard.recentCalls.length ? dashboard.recentCalls.map((item) => (
                        <tr key={item.id} className="hover:bg-hover/60">
                          <td className="whitespace-nowrap px-4 py-3 text-secondary-text">
                            {formatDateTime(item.calledAt, language)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-xs text-secondary-text">
                            {item.userEmail || t('usage.systemUser')}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-foreground">
                            {getCallTypeLabel(item.callType, t)}
                          </td>
                          <td className="min-w-56 px-4 py-3">
                            <div className="max-w-[18rem] truncate font-medium text-foreground">{item.model}</div>
                            {item.stockCode ? <div className="text-xs text-secondary-text">{item.stockCode}</div> : null}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right text-secondary-text">
                            {formatNumber(item.promptTokens, language)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right text-secondary-text">
                            {formatNumber(item.completionTokens, language)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right font-medium text-foreground">
                            {formatNumber(item.totalTokens, language)}
                          </td>
                        </tr>
                      )) : (
                        <tr>
                          <td colSpan={7} className="px-4 py-8 text-center text-secondary-text">
                            {t('usage.noRecentCalls')}
                          </td>
                        </tr>
                      )}
                    </tbody>
                  </table>
                </div>
              </div>
            </section>
          </>
        ) : null}
      </div>
    </AppPage>
  );
};

export default TokenUsagePage;
