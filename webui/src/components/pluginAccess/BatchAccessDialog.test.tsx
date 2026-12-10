import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import BatchAccessDialog from './BatchAccessDialog';

const { api, toast } = vi.hoisted(() => ({
  api: { groups: vi.fn(), batch: vi.fn() },
  toast: { success: vi.fn(), error: vi.fn() },
}));

const label = (key: string, opts?: Record<string, unknown>) => (opts && 'count' in opts ? `${key}(${String(opts.count)})` : key);

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toast }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({ notifyPluginAccessChanged: vi.fn() }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: label, ready: true }),
  Trans: ({ i18nKey, values }: { i18nKey: string; values?: Record<string, unknown> }) => <>{label(i18nKey, values)}</>,
}));

const two = [
  { type: 'skill', id: 'notes', name: 'Notes' },
  { type: 'tool', id: 'scanner', name: 'Scanner' },
];

const groups = [
  { id: 'g0', name: 'Old', description: '', members: [], memberNames: {}, disabled: true, pluginCount: 0 },
  { id: 'g1', name: 'Analysts', description: '', members: ['u2'], memberNames: {}, disabled: false, pluginCount: 0 },
];

describe('BatchAccessDialog (the v0.5 prototype\'s batch modals)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.groups.mockResolvedValue({ data: groups });
    api.batch.mockResolvedValue({ data: { changed: 2, skipped: [] } });
  });

  it('opens on the first enabled group at 可使用, only widening, and applies to every selected plugin', async () => {
    const onDone = vi.fn();
    render(<BatchAccessDialog plugins={two} action="open" onClose={vi.fn()} onDone={onDone} />);
    expect(screen.getByText('batch.title(2)')).toBeInTheDocument();
    const subject = screen.getByRole('combobox', { name: 'batch.subject' });
    await waitFor(() => expect(subject).toHaveValue('group:g1'));
    // The roles come first, then the groups; a disabled group says so.
    expect(screen.getByRole('option', { name: 'roles.all' })).toHaveValue('all:');
    expect(screen.getByRole('option', { name: 'roles.member' })).toHaveValue('role:member');
    expect(screen.getByRole('option', { name: 'scope.disabled' })).toHaveValue('group:g0');
    expect(screen.getByRole('combobox', { name: 'batch.level' })).toHaveValue('use');
    expect(screen.getByRole('radio', { name: /batch.onlyWiden/ })).toBeChecked();

    await userEvent.click(screen.getByRole('button', { name: 'batch.run.open' }));
    await waitFor(() => expect(api.batch).toHaveBeenCalledWith(
      [{ type: 'skill', id: 'notes' }, { type: 'tool', id: 'scanner' }], { kind: 'group', id: 'g1' }, 'use', 'raise',
    ));
    expect(toast.success).toHaveBeenCalledWith('batch.doneOpen', undefined);
    expect(onDone).toHaveBeenCalled();
  });

  it('overrides to the picked level for a role when 覆盖为选定档位 is chosen, and counts what kept a higher level', async () => {
    api.batch.mockResolvedValue({ data: { changed: 1, skipped: [{ type: 'skill', id: 'notes', reason: '已有更高档位' }] } });
    render(<BatchAccessDialog plugins={two} action="open" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'batch.subject' })).toHaveValue('group:g1'));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'batch.subject' }), 'role:member');
    await userEvent.click(screen.getByRole('radio', { name: /batch.replace/ }));
    expect(screen.getByText('batch.replaceHint')).toHaveClass('text-red-600');
    await userEvent.click(screen.getByRole('button', { name: 'batch.run.open' }));
    await waitFor(() => expect(api.batch).toHaveBeenCalledWith(expect.any(Array), { kind: 'role', id: 'member' }, 'use', 'replace'));
    expect(toast.success).toHaveBeenCalledWith('batch.donePreserved(1)', undefined);
  });

  it('hides them when 不可见 is the level picked, and says what that overrides', async () => {
    render(<BatchAccessDialog plugins={two} action="open" onClose={vi.fn()} />);
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'batch.subject' })).toHaveValue('group:g1'));
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'batch.subject' }), 'all:');
    await userEvent.selectOptions(screen.getByRole('combobox', { name: 'batch.level' }), 'deny');
    expect(screen.getByTestId('batch-deny-warning')).toHaveTextContent('batch.denyTitle');
    expect(screen.queryByText('batch.onlyWiden')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'batch.run.deny' }));
    await waitFor(() => expect(api.batch).toHaveBeenCalledWith(expect.any(Array), { kind: 'all' }, 'deny', 'raise'));
    expect(toast.success).toHaveBeenCalledWith('batch.doneDeny', undefined);
  });

  it('counts the plugins that grant the subject directly before 批量撤销 removes those grants', async () => {
    const plugins = [
      // No rule: 全员 is implied, nothing to take away.
      { type: 'skill', id: 'a', name: 'A', scope: [{ label: '全员', level: 'use' as const, kind: 'all' as const }] },
      { type: 'skill', id: 'b', name: 'B', scope: [
        { label: '全员', level: 'use' as const, kind: 'all' as const, id: '' },
        { label: 'Analysts', level: 'use' as const, kind: 'group' as const, id: 'g1' },
      ] },
      { type: 'tool', id: 'c', name: 'C', scope: [{ label: 'Analysts', level: 'deny' as const, kind: 'group' as const, id: 'g1' }] },
    ];
    render(<BatchAccessDialog plugins={plugins} action="revoke" onClose={vi.fn()} />);
    expect(screen.getByText('batch.revokeTitle(3)')).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'batch.level' })).not.toBeInTheDocument();
    const subject = screen.getByRole('combobox', { name: 'batch.revokeSubject' });
    await waitFor(() => expect(subject).toHaveValue('group:g1'));
    expect(screen.getByTestId('batch-revoke-hits')).toHaveTextContent('batch.revokeHits(2)');

    await userEvent.selectOptions(subject, 'all:');
    expect(screen.getByTestId('batch-revoke-hits')).toHaveTextContent('batch.revokeHits(1)');
    await userEvent.selectOptions(subject, 'role:admin');
    expect(screen.getByRole('button', { name: 'batch.run.revoke(0)' })).toBeDisabled();
    await userEvent.selectOptions(subject, 'group:g1');
    await userEvent.click(screen.getByRole('button', { name: 'batch.run.revoke(2)' }));
    await waitFor(() => expect(api.batch).toHaveBeenCalledWith(
      [{ type: 'skill', id: 'a' }, { type: 'skill', id: 'b' }, { type: 'tool', id: 'c' }], { kind: 'group', id: 'g1' }, null, 'raise',
    ));
    expect(toast.success).toHaveBeenCalledWith('batch.doneRevoke', undefined);
  });
});
