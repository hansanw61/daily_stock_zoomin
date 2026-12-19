import React, { useCallback, useState } from 'react';
import { Activity, AlertTriangle, RefreshCw, ShieldCheck } from 'lucide-react';
import {
  stocksApi,
  type MultiYearTaRating,
  type MultiYearTaResponse,
} from '../../api/stocks';
import type { ReportLanguage } from '../../types/analysis';
import { Card } from '../common';
import { DashboardPanelHeader } from '../dashboard';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

interface MultiYearTaCardProps {
  stockCode?: string;
  language?: ReportLanguage;
}

const YEAR_OPTIONS = [3, 5, 10] as const;

const RATING_BADGE_STYLES: Record<MultiYearTaRating, string> = {
  strong_buy: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
  buy: 'border-emerald-400/35 bg-emerald-400/10 text-emerald-200',
  neutral: 'border-amber-400/35 bg-amber-400/10 text-amber-200',
  sell: 'border-rose-400/35 bg-rose-400/10 text-rose-200',
  strong_sell: 'border-rose-500/45 bg-rose-500/15 text-rose-300',
};

const SIGNAL_BAR_STYLES: Record<'bullish' | 'neutral' | 'bearish', string> = {
  bullish: 'bg-emerald-400',
  neutral: 'bg-amber-400',
  bearish: 'bg-rose-400',
};

const SIGNAL_LABELS_ZH: Record<'bullish' | 'neutral' | 'bearish', string> = {
  bullish: '偏多',
  neutral: '中性',
  bearish: '偏空',
};

const SIGNAL_LABELS_EN: Record<'bullish' | 'neutral' | 'bearish', string> = {
  bullish: 'Bullish',
  neutral: 'Neutral',
  bearish: 'Bearish',
};

function fmtSigned(value?: number | null, suffix = '%', digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '-';
  }
  const sign = value > 0 ? '+' : '';
  return `${sign}${value.toFixed(digits)}${suffix}`;
}

function fmtOpt(value?: number | null, suffix = '', digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '-';
  }
  return `${value.toFixed(digits)}${suffix}`;
}

/**
 * On-demand multi-year technical analysis consensus & no-lookahead backtest card.
 */
export const MultiYearTaCard: React.FC<MultiYearTaCardProps> = ({
  stockCode,
  language,
}) => {
  const { language: uiLanguage } = useUiLanguage();
  const isEn = language ? language === 'en' : uiLanguage === 'en';

  const [years, setYears] = useState<number>(5);
  const [conservative, setConservative] = useState<boolean>(true);
  const [loading, setLoading] = useState<boolean>(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<MultiYearTaResponse | null>(null);

  const normalizedCode = (stockCode || '').trim();

  const fetchAnalysis = useCallback(
    async (targetYears: number, targetConservative: boolean) => {
      if (!normalizedCode) {
        return;
      }
      setLoading(true);
      setError(null);
      try {
        const result = await stocksApi.getMultiYearTa(
          normalizedCode,
          targetYears,
          targetConservative,
        );
        setData(result);
      } catch (err) {
        const msg =
          err instanceof Error && err.message
            ? err.message
            : isEn
              ? 'Failed to load multi-year technical analysis.'
              : '無法載入多年期技術分析，請稍後再試。';
        setError(msg);
      } finally {
        setLoading(false);
      }
    },
    [isEn, normalizedCode],
  );

  if (!normalizedCode) {
    return null;
  }

  const handleSelectYears = (nextYears: number) => {
    setYears(nextYears);
    if (data || error) {
      void fetchAnalysis(nextYears, conservative);
    }
  };

  const handleToggleConservative = () => {
    const next = !conservative;
    setConservative(next);
    if (data || error) {
      void fetchAnalysis(years, next);
    }
  };

  const ratingLabel = (item: MultiYearTaResponse): string => {
    if (!isEn) {
      return item.ratingLabel;
    }
    const map: Record<MultiYearTaRating, string> = {
      strong_buy: 'Strong Buy',
      buy: 'Buy',
      neutral: 'Neutral',
      sell: 'Sell',
      strong_sell: 'Strong Sell',
    };
    return map[item.rating] ?? item.ratingLabel;
  };

  const signalLabels = isEn ? SIGNAL_LABELS_EN : SIGNAL_LABELS_ZH;

  return (
    <Card variant="bordered" padding="md" className="space-y-4">
      <DashboardPanelHeader
        eyebrow={isEn ? 'Multi-Year TA' : '多年期回測'}
        title={isEn ? 'Multi-Year Technical Consensus' : '多年期技術共識與明日建議'}
        leading={<Activity className="h-4 w-4 text-cyan" aria-hidden="true" />}
        className="mb-0"
        center={(
          <div className="flex flex-wrap items-center gap-2">
            <div
              className="inline-flex items-center rounded-lg border border-subtle bg-elevated/60 p-0.5"
              role="group"
              aria-label={isEn ? 'Lookback years' : '回溯年數'}
            >
              {YEAR_OPTIONS.map((opt) => {
                const active = years === opt;
                return (
                  <button
                    key={opt}
                    type="button"
                    disabled={loading}
                    onClick={() => handleSelectYears(opt)}
                    aria-label={`${opt}Y`}
                    aria-pressed={active}
                    className={`rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                      active
                        ? 'bg-cyan/20 text-cyan'
                        : 'text-secondary-text hover:text-foreground'
                    }`}
                  >
                    {opt}Y
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              disabled={loading}
              onClick={handleToggleConservative}
              aria-pressed={conservative}
              aria-label={isEn ? 'Conservative guardrail' : '保守風控模式'}
              className={`inline-flex items-center gap-1 rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${
                conservative
                  ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300'
                  : 'border-subtle bg-elevated/50 text-secondary-text hover:text-foreground'
              }`}
            >
              <ShieldCheck className="h-3.5 w-3.5" aria-hidden="true" />
              {isEn ? 'Conservative' : '保守風控'}
            </button>
          </div>
        )}
        actions={(
          <button
            type="button"
            disabled={loading}
            onClick={() => void fetchAnalysis(years, conservative)}
            aria-label={
              data
                ? isEn
                  ? 'Recalculate multi-year TA'
                  : '重新計算多年期分析'
                : isEn
                  ? 'Load multi-year TA'
                  : '載入多年期分析'
            }
            className="inline-flex items-center gap-1.5 rounded-lg border border-cyan/35 bg-cyan/10 px-3 py-1.5 text-xs font-medium text-cyan transition-colors hover:bg-cyan/20 disabled:cursor-not-allowed disabled:opacity-60"
          >
            <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            {loading
              ? isEn
                ? 'Analyzing...'
                : '計算中...'
              : data
                ? isEn
                  ? 'Recalculate'
                  : '重新計算'
                : isEn
                  ? 'Load Multi-Year TA'
                  : '載入多年期分析'}
          </button>
        )}
      />

      {!data && !loading && !error && (
        <p className="text-xs text-muted-text">
          {isEn
            ? `Click "Load Multi-Year TA" to run a ${years}-year 5-dimension consensus and no-lookahead backtest for ${normalizedCode}.`
            : `點擊「載入多年期分析」取得 ${normalizedCode} 近 ${years} 年五大技術維度共識、保守風控點位與無前視偏差歷史回測。`}
        </p>
      )}

      {error && (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-rose-500/35 bg-rose-500/10 px-3 py-2 text-xs text-rose-200"
        >
          <span>{error}</span>
          <button
            type="button"
            disabled={loading}
            onClick={() => void fetchAnalysis(years, conservative)}
            aria-label={isEn ? 'Retry loading multi-year TA' : '重試載入多年期分析'}
            className="rounded border border-rose-400/40 px-2.5 py-1 font-medium text-rose-100 hover:bg-rose-500/20"
          >
            {isEn ? 'Retry' : '重試'}
          </button>
        </div>
      )}

      {data && (
        <div className="space-y-4">
          {/* Tomorrow rating + score + data metadata */}
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-subtle bg-elevated/40 px-4 py-3">
            <div className="flex flex-wrap items-center gap-3">
              <span
                className={`inline-flex items-center rounded-full border px-3 py-1 text-sm font-semibold ${RATING_BADGE_STYLES[data.rating]}`}
              >
                {ratingLabel(data)}
              </span>
              <div className="flex items-baseline gap-1">
                <span className="text-2xl font-bold tabular-nums text-foreground">
                  {data.score.toFixed(1)}
                </span>
                <span className="text-xs text-muted-text">/ 100</span>
              </div>
            </div>
            <div className="text-right text-xs text-muted-text">
              <div>
                {data.stockCode} · {data.years}Y ({data.barsCount}{' '}
                {isEn ? 'bars' : '根日線'})
              </div>
              <div>
                {isEn ? 'As of' : '截止日'}: {data.asOfDate} · {data.dataSource}
              </div>
            </div>
          </div>

          {/* Conservative guardrail banner */}
          {data.guardrailTriggered && data.guardrailNotes.length > 0 && (
            <div className="flex items-start gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
              <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-300" aria-hidden="true" />
              <div className="space-y-0.5">
                <div className="font-medium">
                  {isEn
                    ? `Conservative guardrail adjusted rating (raw: ${data.rawRating})`
                    : `已觸發保守風控降級（原始評級：${data.rawRating}）`}
                </div>
                {data.guardrailNotes.map((note, idx) => (
                  <p key={idx} className="text-amber-100/90">
                    {note}
                  </p>
                ))}
              </div>
            </div>
          )}

          {/* Risk plan summary strip */}
          <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 lg:grid-cols-6">
            <div className="rounded-lg border border-subtle bg-elevated/30 px-3 py-2">
              <div className="text-[11px] text-muted-text">
                {isEn ? 'Latest Close' : '最新收盤'}
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
                {fmtOpt(data.riskPlan.latestClose)}
              </div>
            </div>
            <div className="rounded-lg border border-rose-500/25 bg-rose-500/5 px-3 py-2">
              <div className="text-[11px] text-rose-300/90">
                {isEn ? 'Stop Loss (-2 ATR)' : '停損 (-2 ATR)'}
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-rose-200">
                {fmtOpt(data.riskPlan.stopLoss)}
              </div>
            </div>
            <div className="rounded-lg border border-emerald-500/25 bg-emerald-500/5 px-3 py-2">
              <div className="text-[11px] text-emerald-300/90">
                {isEn ? 'Target 2R (+4 ATR)' : '停利 2R (+4 ATR)'}
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-emerald-200">
                {fmtOpt(data.riskPlan.takeProfit2r)}
              </div>
            </div>
            <div className="rounded-lg border border-subtle bg-elevated/30 px-3 py-2">
              <div className="text-[11px] text-muted-text">MA240</div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
                {fmtOpt(data.riskPlan.ma240)}
              </div>
            </div>
            <div className="rounded-lg border border-subtle bg-elevated/30 px-3 py-2">
              <div className="text-[11px] text-muted-text">
                {isEn ? 'MA20 Bias' : 'MA20 乖離'}
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
                {fmtSigned(data.riskPlan.biasMa20Pct, '%', 1)}
              </div>
            </div>
            <div className="rounded-lg border border-subtle bg-elevated/30 px-3 py-2">
              <div className="text-[11px] text-muted-text">
                {isEn ? 'N-Year Percentile' : '區間分位'}
              </div>
              <div className="mt-0.5 text-sm font-semibold tabular-nums text-foreground">
                {fmtOpt(data.riskPlan.pricePercentilePct, '%', 1)}
              </div>
            </div>
          </div>

          {/* 5-dimension breakdown */}
          <div className="space-y-2.5">
            <h4 className="text-xs font-semibold uppercase tracking-wide text-secondary-text">
              {isEn ? '5-Dimension Breakdown' : '五大技術維度評分'}
            </h4>
            <div className="grid gap-2.5 md:grid-cols-2">
              {data.dimensions.map((dim) => (
                <div
                  key={dim.key}
                  className="rounded-lg border border-subtle bg-elevated/25 px-3 py-2.5"
                >
                  <div className="flex items-center justify-between gap-2 text-xs">
                    <span className="font-medium text-foreground">
                      {dim.name}{' '}
                      <span className="text-muted-text">
                        ({Math.round(dim.weight * 100)}%)
                      </span>
                    </span>
                    <span className="tabular-nums text-secondary-text">
                      <span className="font-semibold text-foreground">
                        {dim.score.toFixed(1)}
                      </span>{' '}
                      · {signalLabels[dim.signal]}
                    </span>
                  </div>
                  <div className="mt-1.5 h-1.5 w-full overflow-hidden rounded-full bg-elevated">
                    <div
                      className={`h-full rounded-full transition-all ${SIGNAL_BAR_STYLES[dim.signal]}`}
                      style={{ width: `${Math.max(0, Math.min(100, dim.score))}%` }}
                    />
                  </div>
                  {dim.reasons.length > 0 && (
                    <p className="mt-1.5 text-[11px] leading-relaxed text-muted-text">
                      {dim.reasons.join('；')}
                    </p>
                  )}
                </div>
              ))}
            </div>
          </div>

          {/* Backtest table */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h4 className="text-xs font-semibold uppercase tracking-wide text-secondary-text">
                {isEn
                  ? 'No-Lookahead Historical Backtest'
                  : '無前視偏差歷史回測'}
              </h4>
              <span className="text-[11px] text-muted-text">
                {data.backtest.periodStart} ~ {data.backtest.periodEnd} ·{' '}
                {data.backtest.evaluatedDays} {isEn ? 'days' : '日'} · Buy &amp; Hold:{' '}
                <strong className="text-foreground">
                  {fmtSigned(data.backtest.buyAndHoldReturnPct, '%', 2)}
                </strong>
              </span>
            </div>
            <div className="overflow-x-auto rounded-lg border border-subtle">
              <table className="w-full text-left text-xs">
                <thead className="bg-elevated/60 text-muted-text">
                  <tr>
                    <th className="px-3 py-2 font-medium">
                      {isEn ? 'Rating' : '評級'}
                    </th>
                    <th className="px-3 py-2 text-right font-medium">
                      {isEn ? 'Signals' : '訊號數'}
                    </th>
                    {([1, 5, 10, 20] as const).map((h) => (
                      <th key={h} className="px-3 py-2 text-right font-medium">
                        T+{h} ({isEn ? 'Win / Avg' : '勝率 / 均報'})
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-subtle/60">
                  {data.backtest.byRating.map((row) => (
                    <tr key={row.rating} className="hover:bg-elevated/25">
                      <td className="px-3 py-2 font-medium text-foreground">
                        {row.label}
                      </td>
                      <td className="px-3 py-2 text-right tabular-nums text-secondary-text">
                        {row.totalSignals}
                      </td>
                      {([1, 5, 10, 20] as const).map((h) => {
                        const stat = row.horizons.find((item) => item.horizonDays === h);
                        if (
                          !stat ||
                          stat.count === 0 ||
                          stat.winRatePct === null ||
                          stat.winRatePct === undefined
                        ) {
                          return (
                            <td
                              key={h}
                              className="px-3 py-2 text-right tabular-nums text-muted-text"
                            >
                              -
                            </td>
                          );
                        }
                        return (
                          <td
                            key={h}
                            className="px-3 py-2 text-right tabular-nums text-secondary-text"
                          >
                            {stat.winRatePct.toFixed(1)}% /{' '}
                            {fmtSigned(stat.avgReturnPct, '%', 2)}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          <p className="text-[11px] leading-relaxed text-muted-text">
            {data.disclaimer}
          </p>
        </div>
      )}
    </Card>
  );
};
