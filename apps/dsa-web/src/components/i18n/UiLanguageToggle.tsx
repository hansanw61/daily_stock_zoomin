import type React from 'react';
import { useEffect, useRef, useState } from 'react';
import { Check, Languages } from 'lucide-react';
import { useUiLanguage } from '../../contexts/UiLanguageContext';
import type { UiLanguage } from '../../i18n/uiText';
import { cn } from '../../utils/cn';

type UiLanguageToggleVariant = 'default' | 'nav' | 'rail';

interface UiLanguageToggleProps {
  variant?: UiLanguageToggleVariant;
  collapsed?: boolean;
  wrapperClassName?: string;
  triggerClassName?: string;
  triggerActiveClassName?: string;
  iconClassName?: string;
  labelClassName?: string;
}

const LANGUAGE_OPTIONS: ReadonlyArray<{ value: UiLanguage; label: string; short: string }> = [
  { value: 'zh-TW', label: '繁體中文', short: '繁' },
  { value: 'zh', label: '简体中文', short: '简' },
  { value: 'en', label: 'English', short: 'EN' },
];

export const UiLanguageToggle: React.FC<UiLanguageToggleProps> = ({
  variant = 'default',
  collapsed = false,
  wrapperClassName,
  triggerClassName,
  triggerActiveClassName,
  iconClassName,
  labelClassName,
}) => {
  const { language, setLanguage, t } = useUiLanguage();
  const [open, setOpen] = useState(false);
  const containerRef = useRef<HTMLDivElement | null>(null);

  const isNavVariant = variant === 'nav';
  const isRailVariant = variant === 'rail';
  const currentOption = LANGUAGE_OPTIONS.find((opt) => opt.value === language) ?? LANGUAGE_OPTIONS[0];

  useEffect(() => {
    if (!open) {
      return;
    }
    const handlePointerDown = (event: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handlePointerDown);
    document.addEventListener('keydown', handleEscape);
    return () => {
      document.removeEventListener('mousedown', handlePointerDown);
      document.removeEventListener('keydown', handleEscape);
    };
  }, [open]);

  const handleSelect = (nextLanguage: UiLanguage) => {
    setLanguage(nextLanguage);
    setOpen(false);
  };

  return (
    <div ref={containerRef} className={cn('relative', isRailVariant ? 'w-full' : '', wrapperClassName)}>
      <button
        type="button"
        onClick={() => setOpen((prev) => !prev)}
        className={cn(
          triggerClassName
            ? triggerClassName
            : isRailVariant
              ? 'flex h-[var(--nav-item-height)] w-full items-center justify-center gap-2.5 rounded-2xl border border-transparent px-2 text-sm leading-none text-secondary-text transition-all hover:bg-[var(--nav-hover-bg)] hover:text-foreground'
              : isNavVariant
                ? 'group relative flex h-12 w-full select-none items-center gap-3 rounded-[1.35rem] border border-transparent px-4 text-sm text-secondary-text transition-all duration-300 hover:bg-hover hover:text-foreground'
                : 'inline-flex h-10 items-center gap-2 rounded-xl border border-border/70 bg-card/80 px-3 text-sm text-secondary-text shadow-soft-card transition-colors hover:bg-hover hover:text-foreground',
          triggerActiveClassName,
          isNavVariant && collapsed ? 'justify-center px-2' : ''
        )}
        aria-label={t('language.toggle')}
        aria-haspopup="menu"
        aria-expanded={open}
        title={t('language.toggle')}
      >
        <Languages className={iconClassName ?? cn('shrink-0', isRailVariant ? 'h-[18px] w-[18px]' : isNavVariant ? 'h-5 w-5' : 'h-4 w-4')} />
        {isRailVariant ? (
          <span className={labelClassName}>{currentOption.short}</span>
        ) : isNavVariant ? (
          collapsed ? null : <span className="truncate text-[1.02rem] font-medium">{currentOption.label}</span>
        ) : (
          <span className="hidden sm:inline">{currentOption.label}</span>
        )}
      </button>

      {open ? (
        <div
          role="menu"
          aria-label={t('language.uiLanguage')}
          className={cn(
            'z-50 min-w-[140px] rounded-xl border border-border/80 bg-card p-1.5 shadow-lg backdrop-blur-md',
            isRailVariant
              ? 'absolute bottom-0 left-full ml-2'
              : isNavVariant
                ? 'absolute bottom-full left-0 mb-2 w-full min-w-[150px]'
                : 'absolute right-0 top-full mt-2'
          )}
        >
          {LANGUAGE_OPTIONS.map((option) => {
            const active = option.value === language;
            return (
              <button
                key={option.value}
                type="button"
                role="menuitemradio"
                aria-checked={active}
                onClick={() => handleSelect(option.value)}
                className={cn(
                  'flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-sm transition-colors',
                  active
                    ? 'bg-primary/12 font-medium text-foreground'
                    : 'text-secondary-text hover:bg-hover hover:text-foreground'
                )}
              >
                <span>{option.label}</span>
                {active ? <Check className="h-4 w-4 shrink-0 text-primary" /> : null}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
};
