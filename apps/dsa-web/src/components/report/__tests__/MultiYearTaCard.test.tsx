import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { stocksApi, type MultiYearTaResponse } from '../../../api/stocks';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { MultiYearTaCard } from '../MultiYearTaCard';

vi.mock('../../../api/stocks', () => ({
  stocksApi: {
    getMultiYearTa: vi.fn(),
  },
}));

const mockResponse: MultiYearTaResponse = {
  stockCode: '2317.TW',
  asOfDate: '2026-12-18',
  years: 5,
  barsCount: 1200,
  dataSource: 'YfinanceFetcher',
  conservativeMode: true,
  score: 72.5,
  rawRating: 'strong_buy',
  rating: 'buy',
  ratingLabel: '買進',
  guardrailTriggered: true,
  guardrailNotes: ['MA20 正乖離率達 +9.2%（>8%），保守風控將「強烈買進」降級為「買進」。'],
  summaryReasons: ['多週期趨勢結構：MA20 高於季線 MA60'],
  dimensions: [
    { key: 'trend', name: '多週期趨勢結構', weight: 0.3, score: 82.0, signal: 'bullish', reasons: ['MA20 高於季線'] },
    { key: 'momentum', name: '動能與擺盪指標', weight: 0.25, score: 70.0, signal: 'bullish', reasons: ['MACD 多頭'] },
    { key: 'volume', name: '量能與資金流向', weight: 0.2, score: 66.0, signal: 'bullish', reasons: ['OBV 偏多'] },
    { key: 'volatility_risk', name: '波動與防追高風控', weight: 0.15, score: 54.0, signal: 'neutral', reasons: ['MA20 乖離偏高'] },
    { key: 'long_term_position', name: '多年期歷史位階', weight: 0.1, score: 60.0, signal: 'neutral', reasons: ['中軸區'] },
  ],
  riskPlan: {
    latestClose: 219.5,
    atr14: 6.2,
    atrPct: 2.82,
    stopLoss: 207.1,
    takeProfit2r: 244.3,
    riskRewardRatio: 2.0,
    ma240: 195.0,
    biasMa20Pct: 9.2,
    pricePercentilePct: 78.5,
    drawdownFromHighPct: -6.4,
  },
  backtest: {
    periodStart: '2022-12-18',
    periodEnd: '2026-12-18',
    evaluatedDays: 959,
    buyAndHoldReturnPct: 85.4,
    byRating: [
      {
        rating: 'strong_buy',
        label: '強烈買進',
        totalSignals: 100,
        horizons: [
          { horizonDays: 1, count: 100, winRatePct: 58.0, avgReturnPct: 0.45, medianReturnPct: 0.3, worstReturnPct: -4.2 },
          { horizonDays: 5, count: 99, winRatePct: 62.6, avgReturnPct: 1.5, medianReturnPct: 1.1, worstReturnPct: -8.0 },
          { horizonDays: 10, count: 98, winRatePct: 65.3, avgReturnPct: 2.8, medianReturnPct: 2.2, worstReturnPct: -10.5 },
          { horizonDays: 20, count: 95, winRatePct: 70.5, avgReturnPct: 5.1, medianReturnPct: 4.3, worstReturnPct: -12.0 },
        ],
      },
      {
        rating: 'buy',
        label: '買進',
        totalSignals: 240,
        horizons: [
          { horizonDays: 1, count: 240, winRatePct: 54.0, avgReturnPct: 0.2, medianReturnPct: 0.1, worstReturnPct: -5.1 },
          { horizonDays: 5, count: 238, winRatePct: 58.0, avgReturnPct: 0.9, medianReturnPct: 0.6, worstReturnPct: -9.0 },
          { horizonDays: 10, count: 235, winRatePct: 61.0, avgReturnPct: 1.8, medianReturnPct: 1.2, worstReturnPct: -11.0 },
          { horizonDays: 20, count: 230, winRatePct: 64.0, avgReturnPct: 3.4, medianReturnPct: 2.5, worstReturnPct: -13.0 },
        ],
      },
      { rating: 'neutral', label: '中立', totalSignals: 300, horizons: [] },
      { rating: 'sell', label: '賣出', totalSignals: 219, horizons: [] },
      { rating: 'strong_sell', label: '強烈賣出', totalSignals: 100, horizons: [] },
    ],
  },
  disclaimer: '本分析僅供參考，不構成投資建議。',
};

function renderCard(stockCode = '2317.TW') {
  return render(
    <UiLanguageProvider>
      <MultiYearTaCard stockCode={stockCode} language="zh" />
    </UiLanguageProvider>,
  );
}

describe('MultiYearTaCard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('loads and renders rating, score, dimensions, risk plan, and backtest without native title attributes', async () => {
    const mockedFn = vi.mocked(stocksApi.getMultiYearTa);
    mockedFn.mockResolvedValueOnce(mockResponse);

    const { container } = renderCard('2317.TW');

    fireEvent.click(screen.getByRole('button', { name: '載入多年期分析' }));

    await waitFor(() => {
      expect(mockedFn).toHaveBeenCalledWith('2317.TW', 5, true);
    });

    expect(await screen.findByText('72.5')).toBeInTheDocument();
    expect(screen.getAllByText('買進').length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText('多週期趨勢結構')).toBeInTheDocument();
    expect(screen.getByText('207.10')).toBeInTheDocument();
    expect(screen.getByText('244.30')).toBeInTheDocument();
    expect(screen.getByText('+85.40%')).toBeInTheDocument();
    expect(screen.getByText(/保守風控降級/)).toBeInTheDocument();
    expect(container.querySelectorAll('[title]').length).toBe(0);
  });

  it('refetches when years or conservative toggle change after initial load', async () => {
    const mockedFn = vi.mocked(stocksApi.getMultiYearTa);
    mockedFn.mockResolvedValue(mockResponse);

    renderCard('2317.TW');

    fireEvent.click(screen.getByRole('button', { name: '載入多年期分析' }));
    await waitFor(() => {
      expect(mockedFn).toHaveBeenLastCalledWith('2317.TW', 5, true);
    });

    fireEvent.click(screen.getByRole('button', { name: '10Y' }));
    await waitFor(() => {
      expect(mockedFn).toHaveBeenLastCalledWith('2317.TW', 10, true);
    });

    fireEvent.click(screen.getByRole('button', { name: '保守風控模式' }));
    await waitFor(() => {
      expect(mockedFn).toHaveBeenLastCalledWith('2317.TW', 10, false);
    });
  });

  it('shows error banner and supports retry', async () => {
    const mockedFn = vi.mocked(stocksApi.getMultiYearTa);
    mockedFn.mockRejectedValueOnce(new Error('Network error'));
    mockedFn.mockResolvedValueOnce(mockResponse);

    renderCard('2317.TW');

    fireEvent.click(screen.getByRole('button', { name: '載入多年期分析' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Network error');

    fireEvent.click(screen.getByRole('button', { name: '重試載入多年期分析' }));
    expect(await screen.findByText('72.5')).toBeInTheDocument();
  });
});
