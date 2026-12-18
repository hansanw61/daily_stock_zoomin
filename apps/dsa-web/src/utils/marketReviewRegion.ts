import type { MarketReviewRegion } from '../types/analysis';

export type { MarketReviewRegion };

export const MARKET_REVIEW_REGION_ORDER: readonly MarketReviewRegion[] = ['cn', 'hk', 'us', 'jp', 'kr', 'tw', 'au'];

export const QUICK_MARKET_REVIEW_REGIONS: readonly MarketReviewRegion[] = ['tw', 'hk', 'cn', 'us'];

const REGION_BY_HISTORY_CODE: Record<string, MarketReviewRegion> = {
  MARKET: 'cn',
  MARKET_CN: 'cn',
  MARKET_HK: 'hk',
  MARKET_US: 'us',
  MARKET_JP: 'jp',
  MARKET_KR: 'kr',
  MARKET_TW: 'tw',
  MARKET_AU: 'au',
};

export function isMarketReviewHistoryCode(code?: string | null): boolean {
  const upper = String(code || '').trim().toUpperCase();
  return Object.prototype.hasOwnProperty.call(REGION_BY_HISTORY_CODE, upper);
}

export function getMarketReviewRegionFromCode(code?: string | null): MarketReviewRegion | null {
  const upper = String(code || '').trim().toUpperCase();
  return REGION_BY_HISTORY_CODE[upper] ?? null;
}

export function serializeMarketReviewRegions(regions: readonly MarketReviewRegion[]): string {
  const ordered = MARKET_REVIEW_REGION_ORDER.filter((region) => regions.includes(region));
  return ordered.join(',');
}
