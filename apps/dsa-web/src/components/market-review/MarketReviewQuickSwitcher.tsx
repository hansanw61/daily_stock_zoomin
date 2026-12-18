import type React from 'react';
import { BarChart3, Play } from 'lucide-react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiTextKey } from '../../i18n/uiText';
import { cn } from '../../utils/cn';
import type { MarketReviewRegion } from '../../utils/marketReviewRegion';

export interface MarketReviewQuickEntry {
  region: MarketReviewRegion;
  recordId?: number;
  name?: string;
  createdAt?: string;
}

interface MarketReviewQuickSwitcherProps {
  entries: readonly MarketReviewQuickEntry[];
  selectedRecordId?: number | null;
  activeRegion?: MarketReviewRegion | null;
  isSubmitting?: boolean;
  variant?: 'bar' | 'grid';
  onSelectRecord: (recordId: number) => void;
  onTriggerRegion?: (region: MarketReviewRegion) => void;
  className?: string;
}

const REGION_LABEL_KEY: Record<MarketReviewRegion, UiTextKey> = {
  cn: 'home.marketRegionCn',
  hk: 'home.marketRegionHk',
  us: 'home.marketRegionUs',
  jp: 'home.marketRegionJp',
  kr: 'home.marketRegionKr',
  tw: 'home.marketRegionTw',
  au: 'home.marketRegionAu',
};

function formatShortDate(createdAt?: string): string {
  if (!createdAt || createdAt.length < 10) {
    return '';
  }
  return createdAt.slice(5, 10);
}

export const MarketReviewQuickSwitcher: React.FC<MarketReviewQuickSwitcherProps> = ({
  entries,
  selectedRecordId = null,
  activeRegion = null,
  isSubmitting = false,
  variant = 'bar',
  onSelectRecord,
  onTriggerRegion,
  className = '',
}) => {
  const { t } = useUiLanguage();

  if (entries.length === 0) {
    return null;
  }

  return (
    <div
      data-testid={variant === 'grid' ? 'market-review-quick-switcher-grid' : 'market-review-quick-switcher-bar'}
      role="group"
      aria-label={t('home.marketReviewQuickSwitch')}
      className={cn(
        variant === 'grid'
          ? 'grid grid-cols-2 gap-1.5'
          : 'flex flex-wrap items-center gap-1.5',
        className,
      )}
    >
      {entries.map((entry) => {
        const label = t(REGION_LABEL_KEY[entry.region]);
        const hasRecord = entry.recordId !== undefined;
        const isSelected = hasRecord
          ? selectedRecordId === entry.recordId
          : activeRegion === entry.region;
        const shortDate = formatShortDate(entry.createdAt);
        const disabled = !hasRecord && (!onTriggerRegion || isSubmitting);

        return (
          <button
            key={entry.region}
            type="button"
            data-testid={
              variant === 'grid' && hasRecord && entry.recordId !== undefined
                ? `daily-history-market-entry-${entry.recordId}`
                : `market-review-quick-${entry.region}`
            }
            data-market-region={entry.region}
            aria-pressed={isSelected}
            disabled={disabled}
            title={
              hasRecord
                ? `${entry.name || label}${entry.createdAt ? ` (${entry.createdAt.slice(0, 10)})` : ''}`
                : t('home.marketReviewRunMarketHint', { region: label })
            }
            onClick={() => {
              if (hasRecord && entry.recordId !== undefined) {
                onSelectRecord(entry.recordId);
              } else if (onTriggerRegion) {
                onTriggerRegion(entry.region);
              }
            }}
            className={cn(
              'inline-flex min-w-0 items-center justify-between gap-1.5 rounded-xl border text-xs transition-colors focus-visible:ring-2 focus-visible:ring-primary/40 focus-visible:outline-none',
              variant === 'grid' ? 'px-2.5 py-2 text-left' : 'h-8 px-2.5 py-1',
              isSelected
                ? 'border-primary/70 bg-primary/15 text-primary shadow-glow-cyan'
                : hasRecord
                  ? 'border-subtle bg-surface/70 text-foreground hover:border-subtle-hover hover:bg-surface-hover'
                  : 'border-dashed border-subtle/80 bg-surface/35 text-secondary-text hover:border-primary/40 hover:text-foreground',
              disabled ? 'cursor-not-allowed opacity-50' : 'cursor-pointer',
            )}
          >
            <span className="inline-flex min-w-0 items-center gap-1.5 truncate font-medium">
              {hasRecord ? (
                <BarChart3 className="h-3.5 w-3.5 shrink-0 opacity-80" aria-hidden="true" />
              ) : (
                <Play className="h-3 w-3 shrink-0 opacity-70" aria-hidden="true" />
              )}
              <span className="truncate">{label}</span>
            </span>
            <span className="shrink-0 font-mono text-[10px] opacity-75">
              {hasRecord ? shortDate : t('home.marketReviewNotGenerated')}
            </span>
          </button>
        );
      })}
    </div>
  );
};
