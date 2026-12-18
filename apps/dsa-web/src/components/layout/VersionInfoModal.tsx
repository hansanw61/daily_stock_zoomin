import type React from 'react';
import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { BarChart3, Calendar, Check, Copy, FileText, History, X } from 'lucide-react';
import versionHistory from '../../data/versionHistory.json';
import { useUiLanguage } from '../../contexts/UiLanguageContext';

interface VersionHistoryEntry {
  version: string;
  date: string;
  note: string;
}

interface VersionInfoModalProps {
  isOpen: boolean;
  onClose: () => void;
}

export const VersionInfoModal: React.FC<VersionInfoModalProps> = ({ isOpen, onClose }) => {
  const { t } = useUiLanguage();
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!isOpen) {
      return undefined;
    }

    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault();
        onClose();
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      document.body.style.overflow = prevOverflow;
    };
  }, [isOpen, onClose]);

  if (!isOpen) {
    return null;
  }

  const historyEntries = (versionHistory.history ?? []) as VersionHistoryEntry[];

  const handleCopyVersion = async () => {
    try {
      if (navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(versionHistory.currentVersion);
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1800);
      }
    } catch {
      setCopied(false);
    }
  };

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={t('version.dialogTitle')}
      data-testid="dsa-version-modal"
      onClick={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm"
    >
      <div className="w-full max-w-lg rounded-2xl border border-border/80 bg-card p-5 shadow-2xl">
        <div className="mb-4 flex items-center justify-between gap-3 border-b border-border/60 pb-3">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-primary-gradient text-[hsl(var(--primary-foreground))] shadow-[0_8px_20px_var(--nav-brand-shadow)]">
              <BarChart3 className="h-4.5 w-4.5" aria-hidden="true" />
            </div>
            <div>
              <h2 className="text-base font-semibold text-foreground">{t('version.dialogTitle')}</h2>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label={t('common.close')}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg border border-border/70 bg-background/60 text-secondary-text transition-colors hover:bg-hover hover:text-foreground"
          >
            <X className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>

        <div className="rounded-xl border border-[hsl(var(--primary))/0.3] bg-background/60 p-4">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="text-xs font-medium text-muted-text">{t('version.versionNumber')}</span>
              <span className="font-mono text-xl font-bold tracking-tight text-foreground">
                {versionHistory.currentVersion}
              </span>
              <span className="rounded-full border border-[hsl(var(--primary))/0.4] bg-[hsl(var(--primary))/0.12] px-2 py-0.5 text-[11px] font-medium text-[hsl(var(--primary))]">
                {t('version.currentBadge')}
              </span>
            </div>
            <button
              type="button"
              onClick={() => void handleCopyVersion()}
              aria-label={t('common.copy')}
              className="inline-flex items-center gap-1 rounded-lg border border-border/70 bg-card/80 px-2 py-1 text-xs text-secondary-text transition-colors hover:bg-hover hover:text-foreground"
            >
              {copied ? (
                <>
                  <Check className="h-3.5 w-3.5 text-emerald-400" aria-hidden="true" />
                  <span className="text-emerald-400">{t('common.copied')}</span>
                </>
              ) : (
                <>
                  <Copy className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{t('common.copy')}</span>
                </>
              )}
            </button>
          </div>

          <div className="mt-3 space-y-2 border-t border-border/50 pt-3 text-sm">
            <div className="flex items-center gap-2 text-secondary-text">
              <Calendar className="h-3.5 w-3.5 shrink-0 text-muted-text" aria-hidden="true" />
              <span className="text-xs text-muted-text">{t('version.updatedDate')}:</span>
              <span className="font-mono text-xs font-medium text-foreground">{versionHistory.updatedAt}</span>
            </div>
            <div className="flex items-start gap-2 text-secondary-text">
              <FileText className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-text" aria-hidden="true" />
              <div className="min-w-0 flex-1">
                <span className="text-xs text-muted-text">{t('version.releaseNote')}:</span>
                <p className="mt-0.5 break-words text-xs leading-relaxed text-foreground">
                  {versionHistory.note}
                </p>
              </div>
            </div>
          </div>
        </div>

        {historyEntries.length > 0 ? (
          <div className="mt-4">
            <div className="mb-2 flex items-center gap-1.5 text-xs font-semibold text-secondary-text">
              <History className="h-3.5 w-3.5 text-muted-text" aria-hidden="true" />
              <span>{t('version.historyTitle')}</span>
            </div>
            <ul className="max-h-56 space-y-2 overflow-y-auto pr-1">
              {historyEntries.map((entry) => (
                <li
                  key={`${entry.version}-${entry.date}`}
                  className="rounded-lg border border-border/50 bg-background/40 px-3 py-2 text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono font-semibold text-foreground">{entry.version}</span>
                    <span className="font-mono text-[11px] text-muted-text">{entry.date}</span>
                  </div>
                  <p className="mt-1 break-words leading-relaxed text-secondary-text">{entry.note}</p>
                </li>
              ))}
            </ul>
          </div>
        ) : null}
      </div>
    </div>,
    document.body,
  );
};
