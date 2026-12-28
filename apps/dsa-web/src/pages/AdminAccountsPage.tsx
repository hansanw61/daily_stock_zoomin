import type React from 'react';
import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Check,
  Clock3,
  FileText,
  RefreshCw,
  Save,
  ShieldCheck,
  Trash2,
  UserPlus,
  Users,
  X,
} from 'lucide-react';
import {
  adminAccountsApi,
  type AccountCounts,
  type BatchDecisionAction,
} from '../api/adminAccounts';
import type { AuthUser, AuthUserRole, AuthUserStatus } from '../api/auth';
import { getParsedApiError, type ParsedApiError } from '../api/error';
import {
  ApiErrorAlert,
  AppPage,
  Badge,
  Button,
  Card,
  Checkbox,
  ConfirmDialog,
  EmptyState,
  Input,
  PageHeader,
  StatCard,
} from '../components/common';
import { SettingsAlert } from '../components/settings';
import { useUiLanguage } from '../contexts/UiLanguageContext';
import type { UiTextKey } from '../i18n/uiText';
import { cn } from '../utils/cn';

const EMPTY_COUNTS: AccountCounts = {
  total: 0,
  pending: 0,
  approved: 0,
  rejected: 0,
  disabled: 0,
  admins: 0,
};

const STATUS_BADGE_VARIANT: Record<AuthUserStatus, 'success' | 'warning' | 'danger' | 'default'> = {
  approved: 'success',
  pending: 'warning',
  rejected: 'danger',
  disabled: 'default',
};

const AdminAccountsPage: React.FC = () => {
  const { t } = useUiLanguage();
  const [activeTab, setActiveTab] = useState<'list' | 'raw'>('list');

  const [accounts, setAccounts] = useState<AuthUser[]>([]);
  const [counts, setCounts] = useState<AccountCounts>(EMPTY_COUNTS);
  const [filePath, setFilePath] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<ParsedApiError | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [selectedPending, setSelectedPending] = useState<Set<string>>(new Set());
  const [isBatching, setIsBatching] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');

  // Add account form
  const [newEmail, setNewEmail] = useState('');
  const [newRole, setNewRole] = useState<AuthUserRole>('user');
  const [newStatus, setNewStatus] = useState<AuthUserStatus>('approved');
  const [newNote, setNewNote] = useState('');
  const [isAdding, setIsAdding] = useState(false);

  // Delete confirmation
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null);

  // Raw editor state
  const [rawContent, setRawContent] = useState('');
  const [rawVersion, setRawVersion] = useState('');
  const [rawLoading, setRawLoading] = useState(false);
  const [rawSaving, setRawSaving] = useState(false);
  const [rawErrors, setRawErrors] = useState<string[]>([]);
  const [rawSuccess, setRawSuccess] = useState<string | null>(null);

  const loadAccounts = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await adminAccountsApi.list();
      setAccounts(data.accounts);
      setCounts(data.counts);
      setFilePath(data.filePath);
      setSelectedPending((prev) => {
        const pendingSet = new Set(data.accounts.filter((a) => a.status === 'pending').map((a) => a.email));
        return new Set([...prev].filter((email) => pendingSet.has(email)));
      });
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  const loadRaw = useCallback(async () => {
    setRawLoading(true);
    setError(null);
    setRawErrors([]);
    try {
      const data = await adminAccountsApi.getRaw();
      setRawContent(data.content);
      setRawVersion(data.version);
      setFilePath(data.filePath);
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setRawLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAccounts();
  }, [loadAccounts]);

  useEffect(() => {
    if (activeTab === 'raw') {
      void loadRaw();
    }
  }, [activeTab, loadRaw]);

  const pendingAccounts = useMemo(
    () => accounts.filter((item) => item.status === 'pending'),
    [accounts]
  );

  const filteredAccounts = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return accounts;
    return accounts.filter(
      (item) =>
        item.email.toLowerCase().includes(q) ||
        item.name.toLowerCase().includes(q) ||
        item.note.toLowerCase().includes(q)
    );
  }, [accounts, searchQuery]);

  const allPendingSelected =
    pendingAccounts.length > 0 && pendingAccounts.every((item) => selectedPending.has(item.email));

  const toggleSelectAllPending = () => {
    if (allPendingSelected) {
      setSelectedPending(new Set());
    } else {
      setSelectedPending(new Set(pendingAccounts.map((item) => item.email)));
    }
  };

  const togglePendingEmail = (email: string) => {
    setSelectedPending((prev) => {
      const next = new Set(prev);
      if (next.has(email)) {
        next.delete(email);
      } else {
        next.add(email);
      }
      return next;
    });
  };

  const handleBatchDecision = async (action: BatchDecisionAction) => {
    const emails = [...selectedPending];
    if (!emails.length || isBatching) return;
    setIsBatching(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const data = await adminAccountsApi.batchDecision(emails, action);
      setAccounts(data.accounts);
      setCounts(data.counts);
      setSelectedPending(new Set());
      setSuccessMsg(t('adminAccounts.batchSuccess', { count: data.updatedCount ?? emails.length }));
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setIsBatching(false);
    }
  };

  const handleAddAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    const trimmed = newEmail.trim();
    if (!trimmed || isAdding) return;
    setIsAdding(true);
    setError(null);
    setSuccessMsg(null);
    try {
      const data = await adminAccountsApi.upsert({
        email: trimmed,
        role: newRole,
        status: newStatus,
        note: newNote.trim(),
      });
      setAccounts(data.accounts);
      setCounts(data.counts);
      setNewEmail('');
      setNewNote('');
      setSuccessMsg(t('adminAccounts.saved'));
    } catch (err) {
      setError(getParsedApiError(err));
    } finally {
      setIsAdding(false);
    }
  };

  const handlePatchAccount = async (
    email: string,
    payload: { role?: AuthUserRole; status?: AuthUserStatus }
  ) => {
    setError(null);
    setSuccessMsg(null);
    try {
      const data = await adminAccountsApi.patch(email, payload);
      setAccounts(data.accounts);
      setCounts(data.counts);
      setSuccessMsg(t('adminAccounts.saved'));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleConfirmDelete = async () => {
    if (!deleteTarget) return;
    const target = deleteTarget;
    setDeleteTarget(null);
    setError(null);
    setSuccessMsg(null);
    try {
      const data = await adminAccountsApi.remove(target);
      setAccounts(data.accounts);
      setCounts(data.counts);
      setSuccessMsg(t('adminAccounts.saved'));
    } catch (err) {
      setError(getParsedApiError(err));
    }
  };

  const handleSaveRaw = async () => {
    if (rawSaving) return;
    setRawSaving(true);
    setRawErrors([]);
    setRawSuccess(null);
    setError(null);
    try {
      const data = await adminAccountsApi.saveRaw(rawContent, rawVersion || undefined);
      setRawVersion(data.version);
      setAccounts(data.accounts);
      setCounts(data.counts);
      setRawSuccess(t('adminAccounts.rawSaved'));
    } catch (err: unknown) {
      const respErrors = (err as { response?: { data?: { errors?: string[] } } })?.response?.data?.errors;
      if (Array.isArray(respErrors) && respErrors.length > 0) {
        setRawErrors(respErrors);
      } else {
        setError(getParsedApiError(err));
      }
    } finally {
      setRawSaving(false);
    }
  };

  return (
    <AppPage>
      <div className="space-y-5">
        <PageHeader
          eyebrow={t('adminAccounts.eyebrow')}
          title={t('adminAccounts.title')}
          description={t('adminAccounts.description')}
          actions={(
            <div className="flex flex-wrap items-center gap-2">
              <div className="inline-flex rounded-xl border border-border/70 bg-card/70 p-1">
                <button
                  type="button"
                  onClick={() => setActiveTab('list')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition-colors',
                    activeTab === 'list'
                      ? 'bg-cyan text-background shadow-soft-card'
                      : 'text-secondary-text hover:bg-hover hover:text-foreground'
                  )}
                >
                  <Users className="h-4 w-4" />
                  <span>{t('adminAccounts.tabList')}</span>
                </button>
                <button
                  type="button"
                  onClick={() => setActiveTab('raw')}
                  className={cn(
                    'inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm transition-colors',
                    activeTab === 'raw'
                      ? 'bg-cyan text-background shadow-soft-card'
                      : 'text-secondary-text hover:bg-hover hover:text-foreground'
                  )}
                >
                  <FileText className="h-4 w-4" />
                  <span>{t('adminAccounts.tabRaw')}</span>
                </button>
              </div>
              <Button
                type="button"
                variant="secondary"
                className="gap-2"
                onClick={() => void (activeTab === 'raw' ? loadRaw() : loadAccounts())}
                disabled={loading || rawLoading}
              >
                <RefreshCw className={cn('h-4 w-4', loading || rawLoading ? 'animate-spin' : '')} />
                <span>{t('usage.refresh')}</span>
              </Button>
            </div>
          )}
        />

        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-4">
          <StatCard
            label={t('adminAccounts.statPending')}
            value={String(counts.pending)}
            icon={<Clock3 className="h-5 w-5" />}
            tone={counts.pending > 0 ? 'primary' : 'default'}
          />
          <StatCard
            label={t('adminAccounts.statApproved')}
            value={String(counts.approved)}
            icon={<Check className="h-5 w-5" />}
          />
          <StatCard
            label={t('adminAccounts.statAdmins')}
            value={String(counts.admins)}
            icon={<ShieldCheck className="h-5 w-5" />}
          />
          <StatCard
            label={t('adminAccounts.statTotal')}
            value={String(counts.total)}
            hint={filePath || undefined}
            icon={<Users className="h-5 w-5" />}
          />
        </div>

        {error ? (
          <ApiErrorAlert
            error={error}
            actionLabel={t('common.retry')}
            onAction={() => void (activeTab === 'raw' ? loadRaw() : loadAccounts())}
          />
        ) : null}

        {successMsg ? (
          <SettingsAlert title={t('common.success')} message={successMsg} variant="success" />
        ) : null}

        {activeTab === 'list' ? (
          <div className="space-y-5">
            <Card className="rounded-2xl">
              <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h3 className="text-lg font-semibold text-foreground">{t('adminAccounts.pendingSectionTitle')}</h3>
                  <p className="mt-1 text-sm text-secondary-text">{t('adminAccounts.pendingSectionDesc')}</p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    variant="primary"
                    size="sm"
                    className="gap-1.5"
                    disabled={selectedPending.size === 0 || isBatching}
                    onClick={() => void handleBatchDecision('approve')}
                  >
                    <Check className="h-4 w-4" />
                    <span>{t('adminAccounts.approveSelected', { count: selectedPending.size })}</span>
                  </Button>
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    className="gap-1.5"
                    disabled={selectedPending.size === 0 || isBatching}
                    onClick={() => void handleBatchDecision('reject')}
                  >
                    <X className="h-4 w-4" />
                    <span>{t('adminAccounts.rejectSelected', { count: selectedPending.size })}</span>
                  </Button>
                </div>
              </div>
              {pendingAccounts.length === 0 ? (
                <EmptyState title={t('adminAccounts.noPending')} description="" />
              ) : (
                <div className="overflow-x-auto">
                  <table className="min-w-full divide-y divide-border/70 text-sm">
                    <thead className="bg-surface-2/60 text-left text-xs uppercase tracking-[0.12em] text-secondary-text">
                      <tr>
                        <th className="w-10 px-3 py-2.5">
                          <Checkbox
                            checked={allPendingSelected}
                            onChange={toggleSelectAllPending}
                            aria-label={t('common.selectAllCurrent')}
                          />
                        </th>
                        <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colEmail')}</th>
                        <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colName')}</th>
                        <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colNote')}</th>
                        <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colUpdatedAt')}</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {pendingAccounts.map((item) => (
                        <tr key={item.email} className="hover:bg-hover/60">
                          <td className="px-3 py-3">
                            <Checkbox
                              checked={selectedPending.has(item.email)}
                              onChange={() => togglePendingEmail(item.email)}
                              aria-label={item.email}
                            />
                          </td>
                          <td className="whitespace-nowrap px-3 py-3 font-medium text-foreground">{item.email}</td>
                          <td className="whitespace-nowrap px-3 py-3 text-secondary-text">{item.name || '-'}</td>
                          <td className="px-3 py-3 text-secondary-text">{item.note || '-'}</td>
                          <td className="whitespace-nowrap px-3 py-3 text-xs text-secondary-text">{item.updatedAt || '-'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Card>

            <Card title={t('adminAccounts.addTitle')} className="rounded-2xl">
              <form onSubmit={handleAddAccount} className="grid gap-3 md:grid-cols-[1.5fr_0.8fr_0.8fr_1.4fr_auto] md:items-end">
                <Input
                  label={t('adminAccounts.colEmail')}
                  type="email"
                  value={newEmail}
                  onChange={(e) => setNewEmail(e.target.value)}
                  placeholder="user@gmail.com"
                  required
                />
                <div className="space-y-1.5">
                  <label className="block text-xs font-medium text-secondary-text" htmlFor="new-account-role">
                    {t('adminAccounts.colRole')}
                  </label>
                  <select
                    id="new-account-role"
                    value={newRole}
                    onChange={(e) => setNewRole(e.target.value as AuthUserRole)}
                    className="h-10 w-full rounded-xl border border-border/70 bg-background px-3 text-sm text-foreground"
                  >
                    <option value="user">{t('adminAccounts.role.user')}</option>
                    <option value="admin">{t('adminAccounts.role.admin')}</option>
                  </select>
                </div>
                <div className="space-y-1.5">
                  <label className="block text-xs font-medium text-secondary-text" htmlFor="new-account-status">
                    {t('adminAccounts.colStatus')}
                  </label>
                  <select
                    id="new-account-status"
                    value={newStatus}
                    onChange={(e) => setNewStatus(e.target.value as AuthUserStatus)}
                    className="h-10 w-full rounded-xl border border-border/70 bg-background px-3 text-sm text-foreground"
                  >
                    <option value="approved">{t('adminAccounts.status.approved')}</option>
                    <option value="pending">{t('adminAccounts.status.pending')}</option>
                    <option value="rejected">{t('adminAccounts.status.rejected')}</option>
                    <option value="disabled">{t('adminAccounts.status.disabled')}</option>
                  </select>
                </div>
                <Input
                  label={t('adminAccounts.colNote')}
                  value={newNote}
                  onChange={(e) => setNewNote(e.target.value)}
                  placeholder=""
                />
                <Button type="submit" variant="primary" className="h-10 gap-1.5" disabled={isAdding}>
                  <UserPlus className="h-4 w-4" />
                  <span>{t('adminAccounts.addButton')}</span>
                </Button>
              </form>
            </Card>

            <Card className="rounded-2xl">
              <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-lg font-semibold text-foreground">{t('adminAccounts.allAccountsTitle')}</h3>
                <div className="w-64">
                  <Input
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder={t('adminAccounts.searchPlaceholder')}
                  />
                </div>
              </div>
              <div className="overflow-x-auto">
                <table className="min-w-full divide-y divide-border/70 text-sm">
                  <thead className="bg-surface-2/60 text-left text-xs uppercase tracking-[0.12em] text-secondary-text">
                    <tr>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colEmail')}</th>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colName')}</th>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colRole')}</th>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colStatus')}</th>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colNote')}</th>
                      <th className="px-3 py-2.5 font-medium">{t('adminAccounts.colUpdatedAt')}</th>
                      <th className="px-3 py-2.5 text-right font-medium">{t('adminAccounts.colActions')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-border/60">
                    {filteredAccounts.map((item) => (
                      <tr key={item.email} className="hover:bg-hover/60">
                        <td className="whitespace-nowrap px-3 py-3 font-medium text-foreground">{item.email}</td>
                        <td className="whitespace-nowrap px-3 py-3 text-secondary-text">{item.name || '-'}</td>
                        <td className="whitespace-nowrap px-3 py-3">
                          <select
                            aria-label={`${item.email} role`}
                            value={item.role}
                            onChange={(e) =>
                              void handlePatchAccount(item.email, { role: e.target.value as AuthUserRole })
                            }
                            className="rounded-lg border border-border/70 bg-background px-2 py-1 text-xs text-foreground"
                          >
                            <option value="user">{t('adminAccounts.role.user')}</option>
                            <option value="admin">{t('adminAccounts.role.admin')}</option>
                          </select>
                        </td>
                        <td className="whitespace-nowrap px-3 py-3">
                          <div className="flex items-center gap-2">
                            <Badge variant={STATUS_BADGE_VARIANT[item.status]}>
                              {t(`adminAccounts.status.${item.status}` as UiTextKey)}
                            </Badge>
                            <select
                              aria-label={`${item.email} status`}
                              value={item.status}
                              onChange={(e) =>
                                void handlePatchAccount(item.email, { status: e.target.value as AuthUserStatus })
                              }
                              className="rounded-lg border border-border/70 bg-background px-2 py-1 text-xs text-foreground"
                            >
                              <option value="approved">{t('adminAccounts.status.approved')}</option>
                              <option value="pending">{t('adminAccounts.status.pending')}</option>
                              <option value="rejected">{t('adminAccounts.status.rejected')}</option>
                              <option value="disabled">{t('adminAccounts.status.disabled')}</option>
                            </select>
                          </div>
                        </td>
                        <td className="max-w-xs truncate px-3 py-3 text-secondary-text">{item.note || '-'}</td>
                        <td className="whitespace-nowrap px-3 py-3 text-xs text-secondary-text">{item.updatedAt || '-'}</td>
                        <td className="whitespace-nowrap px-3 py-3 text-right">
                          <button
                            type="button"
                            onClick={() => setDeleteTarget(item.email)}
                            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-secondary-text transition-colors hover:bg-danger/10 hover:text-danger"
                            aria-label={`${t('common.delete')} ${item.email}`}
                          >
                            <Trash2 className="h-4 w-4" />
                          </button>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          </div>
        ) : (
          <Card className="rounded-2xl">
            <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
              <div>
                <h3 className="text-lg font-semibold text-foreground">{t('adminAccounts.rawTitle')}</h3>
                <p className="mt-1 text-sm text-secondary-text">{t('adminAccounts.rawDesc')}</p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <Button
                  type="button"
                  variant="secondary"
                  size="sm"
                  className="gap-1.5"
                  onClick={() => void loadRaw()}
                  disabled={rawLoading || rawSaving}
                >
                  <RefreshCw className={cn('h-4 w-4', rawLoading ? 'animate-spin' : '')} />
                  <span>{t('adminAccounts.rawReload')}</span>
                </Button>
                <Button
                  type="button"
                  variant="primary"
                  size="sm"
                  className="gap-1.5"
                  onClick={() => void handleSaveRaw()}
                  disabled={rawLoading || rawSaving}
                >
                  <Save className="h-4 w-4" />
                  <span>{t('adminAccounts.rawSave')}</span>
                </Button>
              </div>
            </div>
            <div className="space-y-3">
              {filePath ? (
                <p className="font-mono text-xs text-secondary-text">{filePath}</p>
              ) : null}

              {rawErrors.length > 0 ? (
                <div className="rounded-xl border border-danger/40 bg-danger/10 px-4 py-3 text-sm text-danger">
                  <ul className="list-inside list-disc space-y-1">
                    {rawErrors.map((line, idx) => (
                      <li key={idx} className="font-mono text-xs">
                        {line}
                      </li>
                    ))}
                  </ul>
                </div>
              ) : null}

              {rawSuccess ? (
                <SettingsAlert title={t('common.success')} message={rawSuccess} variant="success" />
              ) : null}

              <textarea
                aria-label={t('adminAccounts.rawTitle')}
                value={rawContent}
                onChange={(e) => setRawContent(e.target.value)}
                rows={16}
                spellCheck={false}
                className="w-full rounded-xl border border-border/70 bg-background p-4 font-mono text-xs leading-6 text-foreground focus:border-cyan focus:outline-none"
                disabled={rawLoading || rawSaving}
              />
            </div>
          </Card>
        )}

        <ConfirmDialog
          isOpen={deleteTarget !== null}
          title={t('adminAccounts.deleteConfirmTitle')}
          message={t('adminAccounts.deleteConfirmMessage', { email: deleteTarget ?? '' })}
          confirmText={t('common.delete')}
          cancelText={t('common.cancel')}
          isDanger
          onConfirm={() => void handleConfirmDelete()}
          onCancel={() => setDeleteTarget(null)}
        />
      </div>
    </AppPage>
  );
};

export default AdminAccountsPage;
