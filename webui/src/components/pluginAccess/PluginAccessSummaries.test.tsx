import type { ReactNode } from 'react';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import {
  HubLinkButton,
  PluginAccessFoot,
  PluginAccessSummaries,
  PluginAccessTags,
  useAssetPageHeader,
  usePersonalCreateLabel,
  usePluginEditBlock,
} from './PluginAccessSummaries';

const { summaries, state, startPluginUse, toasts } = vi.hoisted(() => ({
  summaries: vi.fn(),
  state: { enabled: true, isAdmin: false },
  startPluginUse: vi.fn(),
  toasts: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/api/pluginAccess', () => ({ pluginAccessAPI: { summaries } }));
vi.mock('@/hooks/usePluginAccessStatus', () => ({
  PLUGIN_ACCESS_CHANGED_EVENT: 'flocks:plugin-access-changed',
  usePluginAccessStatus: () => ({ enabled: state.enabled, isAdmin: state.isAdmin, pending: 0 }),
}));
vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, ready: true }),
}));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toasts }));
vi.mock('./startUse', () => ({ startPluginUse }));
vi.mock('./PluginDrawer', () => ({
  default: (props: { target: { type: string; id: string; name: string }; initialTab?: string }) => (
    <div data-testid="stub-dialog" data-tab={props.initialTab}>{`${props.target.type}:${props.target.id}:${props.target.name}`}</div>
  ),
}));
vi.mock('./RequestUseDialog', () => ({
  default: (props: { type: string; id: string; name: string }) => (
    <div data-testid="request-dialog">{`${props.type}:${props.id}:${props.name}`}</div>
  ),
}));

function EditState({ id }: { id: string }) {
  return <span data-testid={`edit-${id}`}>{usePluginEditBlock(id) ?? 'editable'}</span>;
}

function renderPage() {
  return render(
    <MemoryRouter>
      <PluginAccessSummaries type="skill" ids={['mine', 'shared', 'mine']}>
        <span data-testid="tags-shared"><PluginAccessTags id="shared" /></span>
        <PluginAccessFoot id="mine" name="Mine" compact />
        <PluginAccessFoot id="shared" name="Shared" compact />
        <EditState id="mine" />
        <EditState id="shared" />
      </PluginAccessSummaries>
    </MemoryRouter>,
  );
}

describe('PluginAccessSummaries', () => {
  beforeEach(() => {
    summaries.mockReset();
    state.enabled = true;
    state.isAdmin = false;
    summaries.mockResolvedValue({ data: { enabled: true, items: {
      mine: { level: 'edit', ownership: 'personal', isOwner: true, canManage: true, canEdit: true, hasCode: false },
      shared: { level: 'use', ownership: 'personal', ownerName: 'Bo', isOwner: false, canManage: false, canEdit: false, hasCode: false },
    } } });
  });

  it('asks once for the distinct plugins and marks personal ones and what may not be edited', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByTestId('edit-shared')).toHaveTextContent('chip.noEdit'));
    expect(summaries).toHaveBeenCalledTimes(1);
    expect(summaries).toHaveBeenCalledWith('skill', ['mine', 'shared']);
    expect(screen.getByTestId('edit-mine')).toHaveTextContent('editable');
    expect(screen.getByTestId('tags-shared')).toHaveTextContent('Bo');
    // Only the owner gets the share button; a list row's buttons are icons named for the plugin.
    expect(screen.queryByRole('button', { name: /^actions\.(share|grant) Shared$/ })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'actions.use Shared' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'actions.share Mine' }));
    // The plugin drawer opens on its access tab (共享与所有权 for a personal plugin).
    expect(screen.getByTestId('stub-dialog')).toHaveTextContent('skill:mine:Mine');
    expect(screen.getByTestId('stub-dialog')).toHaveAttribute('data-tab', 'access');
  });

  it('asks nothing and changes nothing while the rules are off', async () => {
    state.enabled = false;
    renderPage();
    await Promise.resolve();
    expect(summaries).not.toHaveBeenCalled();
    expect(screen.queryByTestId('access-foot-mine')).not.toBeInTheDocument();
    expect(screen.getByTestId('edit-shared')).toHaveTextContent('editable');
  });

  it('reads the access again when the user comes back to the page, at most once a second', async () => {
    const now = vi.spyOn(Date, 'now').mockReturnValue(10_000);
    try {
      renderPage();
      await waitFor(() => expect(summaries).toHaveBeenCalledTimes(1));
      window.dispatchEvent(new Event('focus'));
      expect(summaries).toHaveBeenCalledTimes(1); // the first answer is not a second old
      now.mockReturnValue(11_500);
      // An admin approved the request meanwhile: the card now says the user may use it.
      summaries.mockResolvedValueOnce({ data: { enabled: true, items: {
        shared: { level: 'use', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false },
      } } });
      window.dispatchEvent(new Event('focus'));
      await waitFor(() => expect(summaries).toHaveBeenCalledTimes(2));
      now.mockReturnValue(13_000);
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
      expect(summaries).toHaveBeenCalledTimes(2);
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
      document.dispatchEvent(new Event('visibilitychange'));
      await waitFor(() => expect(summaries).toHaveBeenCalledTimes(3));
    } finally {
      now.mockRestore();
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
    }
  });

  it('keeps the latest answer when an earlier one comes back after it', async () => {
    let answerFirst: (value: unknown) => void = () => {};
    summaries
      .mockReturnValueOnce(new Promise((resolve) => { answerFirst = resolve; }))
      .mockResolvedValueOnce({ data: { enabled: true, items: {
        shared: { level: 'use', ownership: 'personal', ownerName: 'Now', isOwner: false, canManage: false, canEdit: false, hasCode: false },
      } } });
    renderPage();
    window.dispatchEvent(new Event('flocks:plugin-access-changed'));
    await waitFor(() => expect(screen.getByTestId('tags-shared')).toHaveTextContent('Now'));
    answerFirst({ data: { enabled: true, items: {
      shared: { level: 'view', ownership: 'personal', ownerName: 'Before', isOwner: false, canManage: false, canEdit: false, hasCode: false },
    } } });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByTestId('tags-shared')).toHaveTextContent('Now');
  });

  it('keeps what the cards said when a later reload fails', async () => {
    renderPage();
    await waitFor(() => expect(screen.getByTestId('edit-shared')).toHaveTextContent('chip.noEdit'));
    summaries.mockRejectedValueOnce(new Error('500'));
    window.dispatchEvent(new Event('flocks:plugin-access-changed'));
    await waitFor(() => expect(summaries).toHaveBeenCalledTimes(2));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByTestId('edit-shared')).toHaveTextContent('chip.noEdit');
    expect(screen.getByTestId('tags-shared')).toHaveTextContent('Bo');
  });

  it('keeps everything editable when the summaries cannot be read', async () => {
    summaries.mockRejectedValue(new Error('500'));
    renderPage();
    await waitFor(() => expect(summaries).toHaveBeenCalled());
    expect(screen.getByTestId('edit-shared')).toHaveTextContent('editable');
  });
});

// The prototype's asset cards (技能 / 智能体 / 工作流): badges, who may use it, and the row's buttons.
describe('asset cards', () => {
  const items = {
    mine: { level: 'edit', ownership: 'personal', isOwner: true, canManage: true, canEdit: true, hasCode: false, scope: [] },
    seen: { level: 'view', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false },
    asked: { level: 'view', ownership: 'official', isOwner: false, canManage: false, canEdit: false, hasCode: false, requested: true },
    wide: {
      level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: false,
      scope: [
        { kind: 'all', label: '全员', level: 'use' },
        { kind: 'group', id: 'g1', label: '安全分析组', level: 'edit' },
        { kind: 'user', id: 'u1', label: 'bob', level: 'use' },
      ],
    },
    closed: { level: 'edit', ownership: 'official', isOwner: false, canManage: true, canEdit: true, hasCode: false, scope: [] },
    // A colleague's plugin whose share with everyone waits for the admin: theirs to approve, not to ask for.
    waiting: { level: 'view', ownership: 'personal', ownerName: 'bob', isOwner: false, canManage: false, canEdit: false, hasCode: false },
  };

  function Card({ id, onCard }: { id: string; onCard?: () => void }) {
    return (
      <div data-testid={`card-${id}`} onClick={onCard}>
        <PluginAccessTags id={id} />
        <PluginAccessFoot id={id} name={`Name ${id}`} />
      </div>
    );
  }

  function renderCards(children: ReactNode) {
    return render(
      <MemoryRouter>
        <PluginAccessSummaries type="skill" ids={Object.keys(items)}>{children}</PluginAccessSummaries>
      </MemoryRouter>,
    );
  }

  beforeEach(() => {
    summaries.mockReset();
    startPluginUse.mockReset();
    toasts.success.mockReset();
    toasts.error.mockReset();
    state.enabled = true;
    state.isAdmin = false;
    summaries.mockResolvedValue({ data: { enabled: true, items } });
  });

  it("shows the owner's personal plugin as theirs alone, with 共享 and 去使用", async () => {
    const onCard = vi.fn();
    startPluginUse.mockResolvedValue('/sessions/s1');
    renderCards(<Card id="mine" onCard={onCard} />);
    const foot = await screen.findByTestId('access-foot-mine');
    expect(screen.getByTestId('card-mine')).toHaveTextContent('ownership.personal · ownership.mine');
    expect(screen.getByTestId('card-mine')).toHaveTextContent('level.edit');
    expect(foot).toHaveTextContent('scope.selfOnly');
    await userEvent.click(screen.getByRole('button', { name: 'actions.use' }));
    expect(startPluginUse).toHaveBeenCalledWith({ type: 'skill', id: 'mine', name: 'Name mine' }, expect.any(Function), expect.any(Function));
    await waitFor(() => expect(toasts.success).toHaveBeenCalledWith('use.toast'));
    await userEvent.click(screen.getByRole('button', { name: 'actions.share' }));
    expect(screen.getByTestId('stub-dialog')).toHaveTextContent('skill:mine:Name mine');
    // The buttons are the foot's: the card itself (its detail) does not open.
    expect(onCard).not.toHaveBeenCalled();
  });

  it('says when 去使用 could not open a conversation', async () => {
    startPluginUse.mockRejectedValue({ response: { status: 500, data: { detail: 'session store down' } } });
    renderCards(<Card id="mine" />);
    await userEvent.click(await screen.findByRole('button', { name: 'actions.use' }));
    await waitFor(() => expect(toasts.error).toHaveBeenCalledWith('use.failed', 'session store down'));
  });

  it('lets a member who may only see it ask to use it, once', async () => {
    renderCards(<><Card id="seen" /><Card id="asked" /></>);
    await screen.findByTestId('access-foot-seen');
    expect(screen.getByTestId('card-seen')).toHaveTextContent('ownership.official');
    expect(screen.getByTestId('card-seen')).toHaveTextContent('level.view');
    // No scope for a member: who else may use it is the managers' to see.
    expect(screen.getByTestId('access-foot-seen')).not.toHaveTextContent('scope.');
    await userEvent.click(screen.getByRole('button', { name: 'actions.request' }));
    expect(screen.getByTestId('request-dialog')).toHaveTextContent('skill:seen:Name seen');
    expect(screen.getByRole('button', { name: 'actions.requested' })).toBeDisabled();
  });

  it("shows a manager the first two grants, how many more, and an official plugin open to no one", async () => {
    state.isAdmin = true;
    renderCards(<><Card id="wide" /><Card id="closed" /></>);
    const wide = await screen.findByTestId('access-foot-wide');
    expect(wide).toHaveTextContent('roles.short.all');
    expect(wide).toHaveTextContent('安全分析组');
    expect(wide).not.toHaveTextContent('bob');
    expect(wide).toHaveTextContent('+1');
    expect(screen.getByTestId('access-foot-closed')).toHaveTextContent('scope.notOpened');
    // As the prototype's asset cards: 授权 and 去使用 (the hub's rows keep 去使用 from an admin).
    expect(screen.getAllByRole('button', { name: 'actions.use' })).toHaveLength(2);
    await userEvent.click(screen.getAllByRole('button', { name: 'actions.grant' })[0]);
    expect(screen.getByTestId('stub-dialog')).toHaveTextContent('skill:wide:Name wide');
  });

  it("gives an admin no button on a colleague's plugin whose share waits for them", async () => {
    state.isAdmin = true;
    renderCards(<Card id="waiting" />);
    const foot = await screen.findByTestId('access-foot-waiting');
    expect(screen.getByTestId('card-waiting')).toHaveTextContent('ownership.personal · bob');
    expect(foot.querySelectorAll('button')).toHaveLength(0);
  });

  it('adds nothing to the cards while the rules are off', async () => {
    state.enabled = false;
    renderCards(<Card id="mine" />);
    await Promise.resolve();
    expect(screen.getByTestId('card-mine')).toBeEmptyDOMElement();
    expect(summaries).not.toHaveBeenCalled();
  });
});

describe('usePersonalCreateLabel', () => {
  function Label({ type }: { type: 'skill' | 'workflow' | 'agent' }) {
    return <span data-testid="label">{usePersonalCreateLabel(type) ?? 'page default'}</span>;
  }

  it("names a member's create button for what they make: a personal skill or workflow", () => {
    state.enabled = true;
    state.isAdmin = false;
    const { rerender } = render(<Label type="skill" />);
    expect(screen.getByTestId('label')).toHaveTextContent('assets.newPersonal.skill');
    rerender(<Label type="workflow" />);
    expect(screen.getByTestId('label')).toHaveTextContent('assets.newPersonal.workflow');
  });

  it('names a member\'s new agent personal too', () => {
    state.enabled = true;
    state.isAdmin = false;
    render(<Label type="agent" />);
    expect(screen.getByTestId('label')).toHaveTextContent('assets.newPersonal.agent');
  });

  it("keeps the page's own label for an admin and while the rules are off", () => {
    state.enabled = true;
    state.isAdmin = true;
    const { rerender } = render(<Label type="skill" />);
    expect(screen.getByTestId('label')).toHaveTextContent('page default');
    state.enabled = false;
    state.isAdmin = false;
    rerender(<Label type="workflow" />);
    expect(screen.getByTestId('label')).toHaveTextContent('page default');
  });
});

describe('HubLinkButton', () => {
  it('leads from a capability page to its plugins in the hub while the rules are on, for everyone', () => {
    state.enabled = true;
    state.isAdmin = false;
    const { unmount } = render(<MemoryRouter><HubLinkButton type="workflow" /></MemoryRouter>);
    expect(screen.getByRole('link', { name: 'assets.toHub' })).toHaveAttribute('href', '/hub?type=workflow');
    unmount();
    state.enabled = false;
    render(<MemoryRouter><HubLinkButton type="workflow" /></MemoryRouter>);
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });
});

describe('useAssetPageHeader', () => {
  function Header() {
    const header = useAssetPageHeader('skill');
    return <span data-testid="header">{header ? `${header.title} | ${header.description}` : 'page default'}</span>;
  }

  it("titles a capability page as the prototype while the rules are on, and leaves the page's own otherwise", () => {
    state.enabled = true;
    state.isAdmin = false;
    const { rerender } = render(<Header />);
    expect(screen.getByTestId('header')).toHaveTextContent('assets.header.skill.title | assets.header.skill.description');
    state.enabled = false;
    rerender(<Header />);
    expect(screen.getByTestId('header')).toHaveTextContent('page default');
  });
});
