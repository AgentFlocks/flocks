import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AccessTodoCards from './AccessTodoCards';

const { api, toasts } = vi.hoisted(() => ({
  api: { requests: vi.fn(), approve: vi.fn(), reject: vi.fn() },
  toasts: { success: vi.fn(), error: vi.fn(), warning: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: api }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  PLUGIN_ACCESS_CHANGED_EVENT: 'test:access-changed',
  notifyPluginAccessChanged: () => window.dispatchEvent(new Event('test:access-changed')),
}));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toasts }));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: Record<string, unknown>) => {
      const shown = Object.entries(options ?? {}).filter(([name]) => name !== 'defaultValue');
      return shown.length ? `${key}(${shown.map(([name, value]) => `${name}=${value}`).join(',')})` : key;
    },
    ready: true,
    i18n: { language: 'zh-CN' },
  }),
}));

const base = { type: 'skill', plugin_id: 'notes', proposed_grants: [], status: 'pending', created_at: Date.now() - 5 * 60_000, canCancel: false };
const useRequest = { ...base, id: 'u1', kind: 'use', plugin_name: 'EDR', requester_id: 'u2', requester_name: 'Bo', note: 'on call', canDecide: true };
const shareAll = { ...base, id: 's1', kind: 'share', plugin_name: 'Notes', requester_id: 'u3', requester_name: 'Cy', note: '', canDecide: true, proposed_grants: [{ subject: { kind: 'all' }, level: 'use' }] };
const offer = { ...base, id: 't1', kind: 'transfer', plugin_name: 'Triage', requester_id: 'u4', requester_name: 'Al', target_user_id: 'me', note: 'leaving', canDecide: true };
const mine = { ...useRequest, id: 'm1', plugin_name: 'Mine', canDecide: false, canCancel: true };

describe('AccessTodoCards (the bell\'s 通知与待办)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    api.requests.mockResolvedValue({ data: [useRequest, shareAll, mine, offer] });
    api.approve.mockResolvedValue({ data: { ...useRequest, status: 'approved' } });
    api.reject.mockResolvedValue({ data: { ...offer, status: 'rejected' } });
  });

  it('lists what the user decides, a transfer offered to them first, each as the prototype card', async () => {
    render(<AccessTodoCards />);
    const cards = await screen.findAllByTestId('access-todo');
    expect(api.requests).toHaveBeenCalledWith('pending');
    expect(cards).toHaveLength(3);
    expect(within(cards[0]).getByText('todo.transfer')).toBeInTheDocument();
    expect(within(cards[0]).getByText('todo.transferLine(from=Al,plugin=Triage)')).toBeInTheDocument();
    expect(within(cards[0]).getByText('leaving')).toBeInTheDocument();
    expect(within(cards[0]).getAllByRole('menuitem').map((button) => button.textContent)).toEqual(['requests.refuse', 'requests.accept']);
    expect(within(cards[1]).getByText('requests.kind.use')).toBeInTheDocument();
    expect(within(cards[1]).getByText('todo.requestLine(name=Bo,plugin=EDR)')).toBeInTheDocument();
    expect(within(cards[1]).getByText(/5\s?分钟前/)).toBeInTheDocument();
    expect(within(cards[2]).getByText('requests.kind.shareAll')).toBeInTheDocument();
    expect(within(cards[2]).getAllByRole('menuitem').map((button) => button.textContent)).toEqual(['requests.reject', 'requests.approve']);
    expect(screen.queryByText(/plugin=Mine/)).not.toBeInTheDocument();
  });

  it('decides on the card, and the card goes', async () => {
    render(<AccessTodoCards />);
    const cards = await screen.findAllByTestId('access-todo');
    api.requests.mockResolvedValue({ data: [shareAll, offer] });
    await userEvent.click(within(cards[1]).getByRole('menuitem', { name: 'requests.approve' }));
    await waitFor(() => expect(api.approve).toHaveBeenCalledWith('u1'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.approve');
    await waitFor(() => expect(screen.getAllByTestId('access-todo')).toHaveLength(2));

    api.requests.mockResolvedValue({ data: [shareAll] });
    await userEvent.click(within(screen.getAllByTestId('access-todo')[0]).getByRole('menuitem', { name: 'requests.refuse' }));
    await waitFor(() => expect(api.reject).toHaveBeenCalledWith('t1'));
    expect(toasts.success).toHaveBeenCalledWith('requests.done.refuse');
    await waitFor(() => expect(screen.getAllByTestId('access-todo')).toHaveLength(1));
  });

  it('says when nothing waits, and catches up when something comes in', async () => {
    api.requests.mockResolvedValue({ data: [mine] });
    render(<AccessTodoCards />);
    expect(await screen.findByTestId('access-todo-empty')).toHaveTextContent('todo.empty');
    api.requests.mockResolvedValue({ data: [offer] });
    act(() => { window.dispatchEvent(new Event('test:access-changed')); });
    expect(await screen.findByTestId('access-todo')).toBeInTheDocument();
  });

  it('keeps the card and says so when the decision fails', async () => {
    api.approve.mockRejectedValue(new Error('boom'));
    render(<AccessTodoCards />);
    const cards = await screen.findAllByTestId('access-todo');
    await userEvent.click(within(cards[1]).getByRole('menuitem', { name: 'requests.approve' }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith('requests.failed', expect.any(String)));
    expect(screen.getAllByTestId('access-todo')).toHaveLength(3);
  });
});
