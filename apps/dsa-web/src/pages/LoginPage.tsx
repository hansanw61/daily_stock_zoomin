import type React from 'react';
import { useEffect, useState } from 'react';
import { motion, useMotionValue, useSpring, useTransform } from 'motion/react';
import {
  Ban,
  Clock3,
  Cpu,
  Loader2,
  LogOut,
  Network,
  RefreshCw,
  ShieldCheck,
  TrendingUp,
} from 'lucide-react';
import { useSearchParams } from 'react-router-dom';
import type { ParsedApiError } from '../api/error';
import { isParsedApiError } from '../api/error';
import { Button, ParticleBackground } from '../components/common';
import { UiLanguageToggle } from '../components/i18n/UiLanguageToggle';
import { SettingsAlert } from '../components/settings';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import { useAuth } from '../hooks';
import type { UiTextKey } from '../i18n/uiText';
import { resolveLoginRedirect } from '../utils/loginRedirect';

const OAUTH_ERROR_KEYS: Record<string, UiTextKey> = {
  oauth_not_configured: 'auth.error.oauth_not_configured',
  oauth_denied: 'auth.error.oauth_denied',
  invalid_state: 'auth.error.invalid_state',
  missing_code: 'auth.error.missing_code',
  oauth_exchange_failed: 'auth.error.oauth_exchange_failed',
  email_unverified: 'auth.error.email_unverified',
  account_store_error: 'auth.error.account_store_error',
  session_secret_error: 'auth.error.session_secret_error',
};

const LoginPage: React.FC = () => {
  const {
    googleConfigured,
    loggedIn,
    user,
    isPending,
    isRejectedOrDisabled,
    startGoogleLogin,
    submitAccessRequest,
    refreshStatus,
    logout,
  } = useAuth();
  const { t } = useUiLanguage();
  const [searchParams] = useSearchParams();
  const redirect = resolveLoginRedirect(searchParams.get('redirect'));
  const oauthErrorCode = searchParams.get('error') ?? '';

  const [note, setNote] = useState(user?.note ?? '');
  const [isSubmittingNote, setIsSubmittingNote] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [noteError, setNoteError] = useState<string | ParsedApiError | null>(null);
  const [noteSuccess, setNoteSuccess] = useState<string | null>(null);

  useEffect(() => {
    document.title = t('login.pageTitle');
  }, [t]);

  useEffect(() => {
    if (user?.note !== undefined) {
      setNote(user.note);
    }
  }, [user?.note]);

  const mouseX = useMotionValue(0);
  const mouseY = useMotionValue(0);
  const smoothX = useSpring(mouseX, { damping: 30, stiffness: 200 });
  const smoothY = useSpring(mouseY, { damping: 30, stiffness: 200 });

  useEffect(() => {
    const handleMouseMove = (e: MouseEvent) => {
      mouseX.set(e.clientX / window.innerWidth - 0.5);
      mouseY.set(e.clientY / window.innerHeight - 0.5);
    };
    window.addEventListener('mousemove', handleMouseMove);
    return () => window.removeEventListener('mousemove', handleMouseMove);
  }, [mouseX, mouseY]);

  const oauthErrorMessage = oauthErrorCode
    ? t(OAUTH_ERROR_KEYS[oauthErrorCode] ?? 'login.loginFailed')
    : null;

  const handleSaveNote = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isSubmittingNote) return;
    setNoteError(null);
    setNoteSuccess(null);
    setIsSubmittingNote(true);
    try {
      const result = await submitAccessRequest(note.trim());
      if (result.success) {
        setNoteSuccess(t('auth.noteSaved'));
      } else {
        setNoteError(result.error ?? t('login.loginFailed'));
      }
    } finally {
      setIsSubmittingNote(false);
    }
  };

  const handleRefresh = async () => {
    setIsRefreshing(true);
    try {
      await refreshStatus();
    } finally {
      setIsRefreshing(false);
    }
  };

  return (
    <div className="relative flex min-h-screen flex-col justify-center overflow-hidden bg-[var(--login-bg-main)] py-12 font-sans selection:bg-[var(--login-accent-soft)] sm:px-6 lg:px-8 [perspective:1500px]">
      <ParticleBackground />

      <div className="absolute right-4 top-4 z-30">
        <UiLanguageToggle />
      </div>

      <div className="absolute inset-0 z-0 bg-[linear-gradient(to_right,var(--login-grid-line)_1px,transparent_1px),linear-gradient(to_bottom,var(--login-grid-line)_1px,transparent_1px)] bg-[size:24px_24px] [mask-image:var(--login-grid-mask)]" />

      <motion.div
        style={{
          x: useTransform(smoothX, [-0.5, 0.5], [-50, 50]),
          y: useTransform(smoothY, [-0.5, 0.5], [-50, 50]),
        }}
        className="absolute left-[20%] top-[20%] -z-10 h-[300px] w-[300px] -translate-x-1/2 -translate-y-1/2 rounded-full bg-[var(--login-accent-glow)] blur-[100px]"
      />
      <motion.div
        style={{
          x: useTransform(smoothX, [-0.5, 0.5], [60, -60]),
          y: useTransform(smoothY, [-0.5, 0.5], [60, -60]),
        }}
        className="absolute right-[20%] bottom-[10%] -z-10 h-[400px] w-[400px] translate-x-1/2 translate-y-1/2 rounded-full bg-emerald-600/10 blur-[120px]"
      />

      <div className="sm:mx-auto sm:w-full sm:max-w-md relative z-10">
        <motion.div
          initial={{ opacity: 0, y: -20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.5, ease: 'easeOut' }}
          className="flex flex-col items-center justify-center mb-10 relative"
        >
          <motion.div
            style={{
              x: useTransform(smoothX, [-0.5, 0.5], [-8, 8]),
              y: useTransform(smoothY, [-0.5, 0.5], [-8, 8]),
              rotate: useTransform(smoothX, [-0.5, 0.5], [-0.5, 0.5]),
            }}
            className="pointer-events-none absolute -top-[20vh] -z-10 opacity-80"
          >
            <div className="relative flex h-[120vh] w-[120vh] items-center justify-center rounded-full border border-[var(--login-accent-soft)] bg-gradient-to-br from-[var(--login-accent-soft)] to-[hsl(214_100%_20%_/_0.18)] shadow-[inset_0_0_200px_var(--login-accent-glow)] blur-[4px]">
              <Cpu className="h-[70vh] w-[70vh] text-[hsl(200_80%_22%_/_0.4)] brightness-50" />
              <TrendingUp className="absolute h-[25vh] w-[25vh] translate-x-[15vh] translate-y-[15vh] text-emerald-900/30 brightness-50" />
            </div>
          </motion.div>

          <div className="mt-8 flex flex-col items-center">
            <h2 className="text-4xl font-extrabold tracking-tighter text-[var(--login-text-primary)] sm:text-6xl">
              <span className="bg-gradient-to-r from-[var(--login-text-primary)] via-[var(--login-text-primary)] to-[var(--login-text-secondary)] bg-clip-text text-transparent">
                DAILY{' '}
              </span>
              <span className="bg-gradient-to-r from-[var(--login-brand-start)] to-[var(--login-brand-end)] bg-clip-text text-transparent drop-shadow-[0_0_20px_var(--login-accent-glow)]">
                STOCK
              </span>
            </h2>
            <h3 className="mt-1 text-xl font-bold uppercase tracking-[0.5em] text-[var(--login-text-muted)]">
              Analysis Engine
            </h3>
          </div>

          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            transition={{ delay: 0.3 }}
            className="mt-6 flex items-center gap-2 rounded-full border border-[var(--login-accent-border)] bg-[var(--login-accent-soft)] px-3 py-1 text-[10px] font-medium text-[var(--login-accent-text)] backdrop-blur-sm"
          >
            <Network className="h-3 w-3" />
            <span>GOOGLE OAUTH PROTECTED</span>
          </motion.div>
        </motion.div>

        <motion.div
          initial={{ opacity: 0, scale: 0.95 }}
          animate={{ opacity: 1, scale: 1 }}
          transition={{ duration: 0.5, delay: 0.1 }}
          className="relative group z-20 pointer-events-auto"
        >
          <div className="pointer-events-none absolute -inset-0.5 rounded-3xl bg-gradient-to-b from-[var(--login-accent-glow)] to-[hsl(214_100%_56%_/_0.18)] opacity-50 blur-sm transition duration-1000 group-hover:opacity-100 group-hover:duration-200" />

          <div className="pointer-events-auto relative flex flex-col overflow-hidden rounded-3xl border border-[var(--login-border-card)] bg-[var(--login-bg-card)]/80 p-8 shadow-2xl backdrop-blur-xl">
            <div className="absolute -right-20 -top-20 h-40 w-40 rounded-full bg-[var(--login-accent-soft)] blur-[50px]" />
            <div className="absolute -bottom-20 -left-20 h-40 w-40 rounded-full bg-blue-600/10 blur-[50px]" />

            {loggedIn && isPending && user ? (
              <div className="relative z-10 space-y-5">
                <div>
                  <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight text-[var(--login-text-primary)]">
                    <Clock3 className="h-6 w-6 text-amber-400" />
                    <span>{t('auth.pendingTitle')}</span>
                  </h1>
                  <p className="mt-2 text-sm text-[var(--login-text-secondary)]">
                    {t('auth.pendingDesc')}
                  </p>
                </div>

                <div className="rounded-xl border border-[var(--login-border-card)] bg-background/40 px-4 py-3 text-sm">
                  <p className="font-semibold text-[var(--login-text-primary)]">{user.name || user.email}</p>
                  <p className="text-xs text-[var(--login-text-secondary)]">{user.email}</p>
                </div>

                <form onSubmit={handleSaveNote} className="space-y-4">
                  <div className="space-y-1.5">
                    <label
                      htmlFor="access-request-note"
                      className="block text-sm font-medium text-[var(--login-text-primary)]"
                    >
                      {t('auth.noteLabel')}
                    </label>
                    <textarea
                      id="access-request-note"
                      rows={3}
                      maxLength={300}
                      value={note}
                      onChange={(e) => setNote(e.target.value)}
                      placeholder={t('auth.notePlaceholder')}
                      className="w-full rounded-xl border border-[var(--login-border-card)] bg-background/60 px-3 py-2 text-sm text-[var(--login-text-primary)] placeholder:text-[var(--login-text-muted)] focus:border-[var(--login-accent-border)] focus:outline-none"
                      disabled={isSubmittingNote}
                    />
                  </div>

                  {noteError ? (
                    <SettingsAlert
                      title={t('login.loginFailed')}
                      message={isParsedApiError(noteError) ? noteError.message : noteError}
                      variant="error"
                      className="!border-[var(--login-error-border)] !bg-[var(--login-error-bg)] !text-[var(--login-error-text)]"
                    />
                  ) : null}

                  {noteSuccess ? (
                    <SettingsAlert title={t('common.success')} message={noteSuccess} variant="success" />
                  ) : null}

                  <Button
                    type="submit"
                    variant="primary"
                    size="lg"
                    className="h-11 w-full rounded-xl"
                    disabled={isSubmittingNote}
                  >
                    {isSubmittingNote ? (
                      <Loader2 className="h-4 w-4 animate-spin" />
                    ) : (
                      <span>{t('auth.noteSave')}</span>
                    )}
                  </Button>
                </form>

                <div className="flex flex-col gap-2 pt-2 sm:flex-row">
                  <Button
                    type="button"
                    variant="secondary"
                    className="flex-1 gap-2 rounded-xl"
                    onClick={() => void handleRefresh()}
                    disabled={isRefreshing}
                  >
                    <RefreshCw className={`h-4 w-4 ${isRefreshing ? 'animate-spin' : ''}`} />
                    <span>{t('auth.checkStatus')}</span>
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    className="flex-1 gap-2 rounded-xl"
                    onClick={() => void logout()}
                  >
                    <LogOut className="h-4 w-4" />
                    <span>{t('auth.switchAccount')}</span>
                  </Button>
                </div>
              </div>
            ) : loggedIn && isRejectedOrDisabled && user ? (
              <div className="relative z-10 space-y-5">
                <div>
                  <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight text-[var(--login-text-primary)]">
                    <Ban className="h-6 w-6 text-rose-400" />
                    <span>{t('auth.disabledTitle')}</span>
                  </h1>
                  <p className="mt-2 text-sm text-[var(--login-text-secondary)]">
                    {t('auth.disabledDesc')}
                  </p>
                </div>

                <div className="rounded-xl border border-[var(--login-error-border)] bg-[var(--login-error-bg)] px-4 py-3 text-sm">
                  <p className="font-semibold text-[var(--login-error-text)]">{user.email}</p>
                  <p className="text-xs text-[var(--login-error-text)]/80">
                    {t(`adminAccounts.status.${user.status}` as UiTextKey)}
                  </p>
                </div>

                <Button
                  type="button"
                  variant="secondary"
                  size="lg"
                  className="h-11 w-full gap-2 rounded-xl"
                  onClick={() => void logout()}
                >
                  <LogOut className="h-4 w-4" />
                  <span>{t('auth.switchAccount')}</span>
                </Button>
              </div>
            ) : (
              <div className="relative z-10 space-y-6">
                <div>
                  <h1 className="flex items-center gap-2 text-2xl font-bold tracking-tight text-[var(--login-text-primary)]">
                    <ShieldCheck className="h-6 w-6 text-[var(--login-accent-text)]" />
                    <span>{t('auth.googlePromptTitle')}</span>
                  </h1>
                  <p className="mt-2 text-sm text-[var(--login-text-secondary)]">
                    {t('auth.googlePromptDesc')}
                  </p>
                </div>

                {!googleConfigured ? (
                  <SettingsAlert
                    title={t('login.validationFailed')}
                    message={t('auth.oauthNotConfigured')}
                    variant="error"
                    className="!border-[var(--login-error-border)] !bg-[var(--login-error-bg)] !text-[var(--login-error-text)]"
                  />
                ) : null}

                {oauthErrorMessage ? (
                  <SettingsAlert
                    title={t('login.loginFailed')}
                    message={oauthErrorMessage}
                    variant="error"
                    className="!border-[var(--login-error-border)] !bg-[var(--login-error-bg)] !text-[var(--login-error-text)]"
                  />
                ) : null}

                <Button
                  type="button"
                  variant="primary"
                  size="lg"
                  onClick={() => startGoogleLogin(redirect)}
                  disabled={!googleConfigured}
                  className="group/btn relative h-12 w-full overflow-hidden rounded-xl border-0 bg-gradient-to-r from-[var(--login-brand-button-start)] to-[var(--login-brand-button-end)] font-medium text-[var(--login-button-text)] shadow-lg shadow-[0_18px_36px_hsl(214_100%_8%_/_0.24)] hover:from-[var(--login-brand-button-start-hover)] hover:to-[var(--login-brand-button-end-hover)]"
                >
                  <div className="relative z-10 flex items-center justify-center gap-2.5">
                    <svg className="h-5 w-5" viewBox="0 0 24 24" aria-hidden="true">
                      <path
                        fill="currentColor"
                        d="M21.35 11.1h-9.18v2.73h5.51c-.24 1.28-.96 2.36-2.04 3.09v2.56h3.3c1.93-1.78 3.05-4.4 3.05-7.47 0-.62-.06-1.22-.16-1.81z"
                      />
                      <path
                        fill="currentColor"
                        d="M12.17 21.5c2.75 0 5.06-.91 6.75-2.46l-3.3-2.56c-.91.61-2.08.97-3.45.97-2.65 0-4.9-1.79-5.7-4.2H3.06v2.64C4.74 19.22 8.19 21.5 12.17 21.5z"
                      />
                      <path
                        fill="currentColor"
                        d="M6.47 13.25a5.9 5.9 0 0 1 0-3.79V6.82H3.06a9.99 9.99 0 0 0 0 9.07l3.41-2.64z"
                      />
                      <path
                        fill="currentColor"
                        d="M12.17 5.26c1.5 0 2.84.52 3.9 1.53l2.92-2.92C17.22 2.22 14.91 1.2 12.17 1.2c-3.98 0-7.43 2.28-9.11 5.62l3.41 2.64c.8-2.41 3.05-4.2 5.7-4.2z"
                      />
                    </svg>
                    <span>{t('auth.googleSignIn')}</span>
                  </div>
                </Button>
              </div>
            )}
          </div>
        </motion.div>

        <motion.p
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          transition={{ delay: 0.6 }}
          className="mt-8 text-center font-mono text-xs uppercase tracking-wider text-[var(--login-text-muted)]"
        >
          Google OAuth 2.0 &bull; Admin Approval Required
        </motion.p>
      </div>
    </div>
  );
};

export default LoginPage;
