import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../../contexts/UiLanguageContext';
import { MarketReviewQuickSwitcher } from '../MarketReviewQuickSwitcher';

describe('MarketReviewQuickSwitcher', () => {
  it('switches to existing market review records and triggers ungenerated regions', () => {
    const onSelectRecord = vi.fn();
    const onTriggerRegion = vi.fn();

    render(
      <UiLanguageProvider>
        <MarketReviewQuickSwitcher
          entries={[
            { region: 'tw', recordId: 101, name: '台股大盤復盤', createdAt: '2026-12-14T14:00:00+08:00' },
            { region: 'hk' },
            { region: 'cn', recordId: 102, name: '陸股大盤復盤', createdAt: '2026-12-14T15:00:00+08:00' },
            { region: 'us', recordId: 103, name: '美股大盤復盤', createdAt: '2026-12-14T06:00:00+08:00' },
          ]}
          selectedRecordId={101}
          onSelectRecord={onSelectRecord}
          onTriggerRegion={onTriggerRegion}
        />
      </UiLanguageProvider>,
    );

    const twButton = screen.getByTestId('market-review-quick-tw');
    const hkButton = screen.getByTestId('market-review-quick-hk');
    const usButton = screen.getByTestId('market-review-quick-us');

    expect(twButton).toHaveAttribute('aria-pressed', 'true');
    expect(usButton).toHaveAttribute('aria-pressed', 'false');

    fireEvent.click(usButton);
    expect(onSelectRecord).toHaveBeenCalledWith(103);

    fireEvent.click(hkButton);
    expect(onTriggerRegion).toHaveBeenCalledWith('hk');
  });
});
