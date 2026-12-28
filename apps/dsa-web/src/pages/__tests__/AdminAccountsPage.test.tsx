import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UiLanguageProvider } from '../../contexts/UiLanguageContext';
import AdminAccountsPage from '../AdminAccountsPage';

const { list, batchDecision, upsert, patch, remove, getRaw, saveRaw } = vi.hoisted(() => ({
  list: vi.fn(),
  batchDecision: vi.fn(),
  upsert: vi.fn(),
  patch: vi.fn(),
  remove: vi.fn(),
  getRaw: vi.fn(),
  saveRaw: vi.fn(),
}));

vi.mock('../../api/adminAccounts', () => ({
  adminAccountsApi: {
    list,
    batchDecision,
    upsert,
    patch,
    remove,
    getRaw,
    saveRaw,
  },
}));

const initialResponse = {
  accounts: [
    {
      email: 'hans.anw61@gmail.com',
      name: 'Hans',
      role: 'admin',
      status: 'approved',
      note: 'Default admin',
      updatedAt: '2026-12-28T10:00:00+08:00',
    },
    {
      email: 'pending@gmail.com',
      name: 'Pending User',
      role: 'user',
      status: 'pending',
      note: 'Please approve',
      updatedAt: '2026-12-28T11:00:00+08:00',
    },
  ],
  counts: {
    total: 2,
    pending: 1,
    approved: 1,
    rejected: 0,
    disabled: 0,
    admins: 1,
  },
  filePath: 'data/auth_accounts.txt',
};

describe('AdminAccountsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    window.localStorage.setItem('dsa.uiLanguage', 'zh');
    list.mockResolvedValue(initialResponse);
    batchDecision.mockResolvedValue({
      ...initialResponse,
      updatedCount: 1,
      counts: { ...initialResponse.counts, pending: 0, approved: 2 },
    });
    getRaw.mockResolvedValue({
      content: 'hans.anw61@gmail.com | admin | approved | Hans | Default admin |\n',
      version: 'v1',
      filePath: 'data/auth_accounts.txt',
    });
    saveRaw.mockResolvedValue({
      version: 'v2',
      accounts: initialResponse.accounts,
      counts: initialResponse.counts,
      filePath: 'data/auth_accounts.txt',
    });
  });

  it('allows selecting pending accounts and batch approving them', async () => {
    render(
      <UiLanguageProvider>
        <AdminAccountsPage />
      </UiLanguageProvider>
    );

    const checkbox = await screen.findByLabelText('pending@gmail.com');
    fireEvent.click(checkbox);
    fireEvent.click(screen.getByRole('button', { name: '同意所选账号 (1)' }));

    await waitFor(() =>
      expect(batchDecision).toHaveBeenCalledWith(['pending@gmail.com'], 'approve')
    );
  });

  it('loads and saves raw plain-text accounts file', async () => {
    render(
      <UiLanguageProvider>
        <AdminAccountsPage />
      </UiLanguageProvider>
    );

    fireEvent.click(await screen.findByRole('button', { name: '直接编辑文字档' }));
    const editor = await screen.findByLabelText('纯文本账号清单编辑器');
    fireEvent.change(editor, {
      target: { value: 'hans.anw61@gmail.com | admin | approved\nvip@gmail.com | user | approved\n' },
    });
    fireEvent.click(screen.getByRole('button', { name: '储存并套用' }));

    await waitFor(() =>
      expect(saveRaw).toHaveBeenCalledWith(
        'hans.anw61@gmail.com | admin | approved\nvip@gmail.com | user | approved\n',
        'v1'
      )
    );
  });
});
