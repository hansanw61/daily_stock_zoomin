import apiClient from './index';
import { toCamelCase } from './utils';
import { resolveActiveUiLanguage } from '../utils/format';

export type ExtractItem = {
  code?: string | null;
  name?: string | null;
  confidence: string;
};

export type ExtractFromImageResponse = {
  codes: string[];
  items?: ExtractItem[];
  rawText?: string;
};

export type StockKLineItem = {
  date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume?: number | null;
  amount?: number | null;
  changePercent?: number | null;
};

export type StockHistoryResponse = {
  stockCode: string;
  stockName?: string | null;
  period: string;
  data: StockKLineItem[];
  priceAdjustment?: 'forward' | 'backward' | 'unadjusted' | 'unknown' | null;
  ohlcSynthesized?: boolean | null;
};

export type MultiYearTaRating = 'strong_buy' | 'buy' | 'neutral' | 'sell' | 'strong_sell';
export type MultiYearTaSignal = 'bullish' | 'neutral' | 'bearish';

export type MultiYearTaDimension = {
  key: string;
  name: string;
  weight: number;
  score: number;
  signal: MultiYearTaSignal;
  reasons: string[];
};

export type MultiYearTaRiskPlan = {
  latestClose: number;
  atr14: number;
  atrPct: number;
  stopLoss: number;
  takeProfit2r: number;
  riskRewardRatio: number;
  ma240?: number | null;
  biasMa20Pct?: number | null;
  pricePercentilePct?: number | null;
  drawdownFromHighPct?: number | null;
};

export type MultiYearTaHorizonStats = {
  horizonDays: number;
  count: number;
  winRatePct?: number | null;
  avgReturnPct?: number | null;
  medianReturnPct?: number | null;
  worstReturnPct?: number | null;
};

export type MultiYearTaRatingBacktest = {
  rating: MultiYearTaRating;
  label: string;
  totalSignals: number;
  horizons: MultiYearTaHorizonStats[];
};

export type MultiYearTaBacktestSummary = {
  periodStart: string;
  periodEnd: string;
  evaluatedDays: number;
  buyAndHoldReturnPct: number;
  byRating: MultiYearTaRatingBacktest[];
};

export type MultiYearTaResponse = {
  stockCode: string;
  asOfDate: string;
  years: number;
  barsCount: number;
  dataSource: string;
  conservativeMode: boolean;
  score: number;
  rawRating: MultiYearTaRating;
  rating: MultiYearTaRating;
  ratingLabel: string;
  guardrailTriggered: boolean;
  guardrailNotes: string[];
  summaryReasons: string[];
  dimensions: MultiYearTaDimension[];
  riskPlan: MultiYearTaRiskPlan;
  backtest: MultiYearTaBacktestSummary;
  disclaimer: string;
};

export const stocksApi = {
  async extractFromImage(file: File): Promise<ExtractFromImageResponse> {
    const formData = new FormData();
    formData.append('file', file);

    const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
    const response = await apiClient.post(
      '/api/v1/stocks/extract-from-image',
      formData,
      {
        headers,
        timeout: 60000, // Vision API can be slow; 60s
      },
    );

    const data = response.data as { codes?: string[]; items?: ExtractItem[]; raw_text?: string };
    return {
      codes: data.codes ?? [],
      items: data.items,
      rawText: data.raw_text,
    };
  },

  async parseImport(file?: File, text?: string): Promise<ExtractFromImageResponse> {
    if (file) {
      const formData = new FormData();
      formData.append('file', file);
      const headers: { [key: string]: string | undefined } = { 'Content-Type': undefined };
      const response = await apiClient.post('/api/v1/stocks/parse-import', formData, { headers });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    if (text) {
      const response = await apiClient.post('/api/v1/stocks/parse-import', { text });
      const data = response.data as { codes?: string[]; items?: ExtractItem[] };
      return { codes: data.codes ?? [], items: data.items };
    }
    throw new Error(
      resolveActiveUiLanguage() === 'en'
        ? 'Please provide a file or paste text'
        : '请提供文件或粘贴文本',
    );
  },

  async getHistory(
    stockCode: string,
    days = 60,
    period: 'daily' | 'weekly' | 'monthly' = 'daily',
  ): Promise<StockHistoryResponse> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/stocks/${encodeURIComponent(stockCode)}/history`,
      { params: { period, days } },
    );
    return toCamelCase<StockHistoryResponse>(response.data);
  },

  async getMultiYearTa(
    stockCode: string,
    years = 5,
    conservative = true,
  ): Promise<MultiYearTaResponse> {
    const response = await apiClient.get<Record<string, unknown>>(
      `/api/v1/stocks/${encodeURIComponent(stockCode)}/multi-year-ta`,
      {
        params: { years, conservative },
        timeout: 30000,
      },
    );
    return toCamelCase<MultiYearTaResponse>(response.data);
  },
};
