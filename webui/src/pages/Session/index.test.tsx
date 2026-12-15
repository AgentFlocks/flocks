vi.mock('@/api/trajectory', () => ({
  getTrajectory: vi.fn().mockResolvedValue({ sessionID: 'session-1', records: [], hasOlder: false, before: null, hasNewer: false, messageCount: 0 }),
}));
import React from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import KeepAlivePanes from '@/components/layout/KeepAlivePanes';
import { findActiveTabHref } from '@/utils/layoutTabs';
import { __resetChatModelResourcesForTesting } from '@/hooks/useChatModelResources';
import { __resetReaStateForTesting } from '@/features/rea/useRea';
import { formatRelativeTime } from '@/utils/time';
import SessionPage from './index';
import { noteSessionListChange } from '@/hooks/useSessions';
import type { SessionContextFile, SessionContextSnapshot } from '@/api/session';
import type { SessionContextPanelProps } from './SessionContextPanel';
import type { SSEChatEvent } from '@/features/session-chat/sseRouting';
import { __resetExtensionSlotCacheForTesting } from '@/components/extensions/ExtensionSlot';
import type { SessionStartHook } from '@/extensions/registry';
import type { SessionChatProps } from '@/components/common/SessionChat';

// Extensions see the session page only through its slots; tests register
// slot components here and clear them again.
const extensionRegistry = vi.hoisted(() => ({
  routes: [],
  navItems: [],
  settingsSections: [],
  slots: [] as Array<{ id: string; slot: string; component: React.ComponentType<{ context: Record<string, unknown> }> }>,
  i18n: {},
}));
vi.mock('@ext/registry', () => ({ __esModule: true, default: extensionRegistry }));

const sessionChatSSERef = vi.hoisted(() => ({ current: undefined as ((event: SSEChatEvent) => void) | undefined }));
const contextPanelPropsRef = vi.hoisted(() => ({ current: null as SessionContextPanelProps | null }));
vi.mock('./SessionContextPanel', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./SessionContextPanel')>();
  return {
    default: (props: SessionContextPanelProps) => {
      contextPanelPropsRef.current = props;
      return <actual.default {...props} />;
    },
  };
});
vi.mock('@/components/common/FilePreview', () => ({
  FilePreviewRenderer: ({ node, content }: any) => <div data-testid="file-preview">{node.name}:{content}</div>,
  PreviewModal: () => null,
}));

const initialActionProbe = vi.hoisted(() => ({ enabled: false, delivered: vi.fn() }));
// SessionChat shows the welcome screen for any conversation without messages; the mock does so for
// conversations with an id only when a test asks for it.
const welcomeProbe = vi.hoisted(() => ({ forSessions: false }));
const sendWelcomePrompt = vi.hoisted(() => vi.fn());

const sessionStatusSSEOptionsRef = vi.hoisted(() => ({
  current: null as null | {
    onEvent: (event: { type: string; properties?: Record<string, unknown> }) => void;
    onReconnect?: () => void;
  },
}));

const {
  client,
  sessionApi,
  updateSessionTitle,
  removeSession,
  removeSessions,
  addSession,
  refetchSessions,
  useSessions,
  useAgents,
  useProviders,
  defaultModelAPI,
  modelV2API,
  modelSettingsAPI,
  hubAPI,
  workflowAPI,
  skillAPI,
  toast,
} = vi.hoisted(() => ({
  client: {
    delete: vi.fn(),
    get: vi.fn(),
    patch: vi.fn(),
    post: vi.fn(),
  },
  sessionApi: {
    archive: vi.fn(),
    delete: vi.fn(),
    get: vi.fn(),
    getContext: vi.fn(),
    getContextFile: vi.fn(),
    getMessages: vi.fn(),
    list: vi.fn(),
    listGrouped: vi.fn(),
    moveToProject: vi.fn(),
    readContextFile: vi.fn(),
    contextFilePreviewUrl: vi.fn((sessionId: string, resourceId: string) => `/api/session/${sessionId}/context/files/${resourceId}/preview`),
    contextFileDownloadUrl: vi.fn((sessionId: string, resourceId: string) => `/api/session/${sessionId}/context/files/${resourceId}/download`),
    listContextRoot: vi.fn(),
    readContextRootFile: vi.fn(),
    contextRootPreviewUrl: vi.fn(),
    contextRootDownloadUrl: vi.fn(),
    addContextFolder: vi.fn(),
    removeContextFolder: vi.fn(),
    update: vi.fn(),
  },
  updateSessionTitle: vi.fn(),
  removeSession: vi.fn(),
  removeSessions: vi.fn(),
  addSession: vi.fn(),
  refetchSessions: vi.fn(),
  useSessions: vi.fn(),
  useAgents: vi.fn(),
  useProviders: vi.fn(),
  defaultModelAPI: {
    getResolved: vi.fn(),
  },
  modelV2API: {
    listDefinitions: vi.fn(),
  },
  modelSettingsAPI: {
    get: vi.fn(),
  },
  hubAPI: {
    catalog: vi.fn(),
    install: vi.fn(),
    installStream: vi.fn(),
  },
  workflowAPI: {
    listSummaries: vi.fn(),
  },
  skillAPI: {
    status: vi.fn(),
  },
  toast: {
    error: vi.fn(),
    info: vi.fn(),
    success: vi.fn(),
    warning: vi.fn(),
  },
}));

vi.mock('@/api/client', () => ({
  __esModule: true,
  default: client,
  getApiBase: () => '',
}));

vi.mock('@/api/session', () => ({
  sessionApi,
}));

vi.mock('@/api/hub', () => ({
  hubAPI,
}));

vi.mock('@/api/workflow', () => ({
  workflowAPI,
}));

vi.mock('@/api/skill', () => ({
  skillAPI,
}));

vi.mock('@/hooks/useSessions', () => ({
  SESSION_HISTORY_PAGE_SIZE: 20,
  noteSessionListChange: vi.fn(),
  useSessions,
}));

vi.mock('@/hooks/useAgents', () => ({
  useAgents,
}));

vi.mock('@/hooks/useProviders', () => ({
  useProviders,
}));

vi.mock('@/hooks/useSSE', () => ({
  useSSE: (options: typeof sessionStatusSSEOptionsRef.current) => {
    sessionStatusSSEOptionsRef.current = options;
    return {
      status: 'connected',
      retryCount: 0,
      reconnect: vi.fn(),
      disconnect: vi.fn(),
    };
  },
}));

vi.mock('@/api/provider', () => ({
  defaultModelAPI,
  modelV2API,
  modelSettingsAPI,
}));

vi.mock('@/components/common/Toast', () => ({
  useToast: () => toast,
}));

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'user-1', username: 'admin', role: 'admin' } }),
}));

vi.mock('@/components/common/LoadingSpinner', () => ({
  default: () => <div>loading-spinner</div>,
}));

vi.mock('@/components/common/DelegateDetailSheet', () => ({
  default: ({ open, onClose, sessionId }: { open: boolean; onClose: () => void; sessionId: string }) => open
    ? <div role="dialog" aria-label="BTW" data-session-id={sessionId}><button onClick={onClose}>close-btw</button></div> : null,
}));

vi.mock('@/components/common/SessionChat', () => ({
  __esModule: true,
  buildInstructionDisplayText: (label: string) => `@@flocks-instruction:${label}`,
  default: function MockSessionChat({
    sessionId,
    mentionAgents,
    toolbarSlot,
    composerAddMenuSlot,
    onComposerAddMenuOpenChange,
    onSseStatusChange,
    centerToolbarSlot,
    welcomeContent,
    initialMessage,
    onInitialMessageConsumed,
    initialDisplayText,
    initialOptimisticMessage,
    focusMessageId,
    onCreateAndSend,
    onSSEEvent,
    onOpenContextFile,
    onOpenBtw,
    agentName,
    model,
    executionMode,
    reasoningEffort,
    resolveReasoningEffort,
    onExecutionModeAccepted,
    supportsVision,
    contextWindowTokens,
    display,
    hideInput,
    composerPrefill,
    onComposerPrefillApplied,
  }: {
    onOpenBtw?: (question?: string) => Promise<void>;
    composerPrefill?: { id: string; text: string } | null;
    onComposerPrefillApplied?: (id: string) => void;
    onInitialMessageConsumed?: () => void;
    sessionId?: string | null;
    agentName?: string;
    mentionAgents?: Array<{ name: string }>;
    toolbarSlot?: React.ReactNode;
    composerAddMenuSlot?: React.ReactNode | ((actions: {
      closeMenu: () => void;
      insertMention: (agentName: string) => void;
      insertReference: (value: string, kind: 'workflow' | 'skill') => void;
    }) => React.ReactNode);
    onComposerAddMenuOpenChange?: (open: boolean) => void;
    centerToolbarSlot?: React.ReactNode;
    welcomeContent?: SessionChatProps['welcomeContent'];
    initialMessage?: string | null;
    initialDisplayText?: string | null;
    initialOptimisticMessage?: {
      id: string;
      sessionID: string;
      parts: Array<{
        type: string;
        text?: string;
        metadata?: { displayText?: string };
      }>;
    } | null;
    focusMessageId?: string | null;
    model?: { providerID: string; modelID: string } | null;
    executionMode?: 'build' | 'plan' | 'goal';
    reasoningEffort?: string | null;
    resolveReasoningEffort?: () => Promise<string | null>;
    onExecutionModeAccepted?: (mode: 'build' | 'plan' | 'goal') => void;
    supportsVision?: boolean;
    contextWindowTokens?: number | null;
    hideInput?: boolean;
    display?: {
      compact?: boolean;
      showActions?: boolean;
      showTimestamp?: boolean;
      collapseIntermediateSteps?: boolean;
      processGroupsDefaultOpen?: boolean;
      processGroupsOpenWhileActive?: boolean;
    };
    onCreateAndSend?: (
      text: string,
      imageParts?: unknown[],
      agentOverride?: string,
      modelOverride?: unknown,
      options?: { displayText?: string },
      executionModeOverride?: 'build' | 'plan' | 'goal',
    ) => Promise<unknown> | unknown;
    onSSEEvent?: (event: { type: string; properties?: Record<string, unknown> }) => void;
    onOpenContextFile?: (resourceID: string) => void;
    onSseStatusChange?: (status: 'connecting' | 'connected' | 'disconnected' | 'reconnecting' | 'failed') => void;
  }) {
    sessionChatSSERef.current = onSSEEvent;
    // Like SessionChat: an existing conversation starts from its saved draft.
    const [input, setInput] = React.useState(() => (
      sessionId ? window.localStorage.getItem(`flocks:chat-draft:${sessionId}`) ?? '' : ''
    ));
    React.useEffect(() => {
      if (!composerPrefill) return;
      setInput(composerPrefill.text);
      onComposerPrefillApplied?.(composerPrefill.id);
    }, [composerPrefill, onComposerPrefillApplied]);
    // What resolveReasoningEffort gave when a send asked for it ('none' for no level).
    const [resolvedReasoningEffort, setResolvedReasoningEffort] = React.useState('');
    const delivered = React.useRef(false);
    React.useEffect(() => {
      if (!initialActionProbe.enabled || !initialMessage || delivered.current) return;
      delivered.current = true;
      initialActionProbe.delivered(sessionId, initialMessage);
      onInitialMessageConsumed?.();
    }, [sessionId, initialMessage, onInitialMessageConsumed]);
    return (
      <div
        data-testid="session-chat"
        data-agent-name={agentName ?? ''}
        data-mention-agents={(mentionAgents ?? []).map((a) => a.name).join(',')}
        data-model={model ? `${model.providerID}/${model.modelID}` : ''}
        data-execution-mode={executionMode ?? ''}
        data-reasoning-effort={reasoningEffort ?? ''}
        data-resolved-reasoning-effort={resolvedReasoningEffort}
        data-supports-vision={String(Boolean(supportsVision))}
        data-context-window={contextWindowTokens ?? ''}
        data-collapse-intermediate={String(Boolean(display?.collapseIntermediateSteps))}
        data-process-groups-default-open={String(Boolean(display?.processGroupsDefaultOpen))}
        data-process-groups-open-while-active={String(Boolean(display?.processGroupsOpenWhileActive))}
        data-hide-input={String(Boolean(hideInput))}
        data-initial-message={initialMessage ?? ''}
        data-initial-display={initialDisplayText ?? ''}
        data-optimistic-id={initialOptimisticMessage?.id ?? ''}
        data-optimistic-text={initialOptimisticMessage?.parts.find((part) => part.type === 'text')?.text ?? ''}
        data-optimistic-display={initialOptimisticMessage?.parts.find((part) => part.type === 'text')?.metadata?.displayText ?? ''}
        data-focus-message={focusMessageId ?? ''}
      >
        {sessionId ?? 'no-session'}
        <button type="button" onClick={() => onOpenContextFile?.('requested-file')}>mock-open-context-file</button>
        <button type="button" onClick={() => void onOpenBtw?.("follow-up")}>mock-btw-command</button>
        <button type="button" onClick={() => onSSEEvent?.({ type: 'session.context.updated', properties: { sessionID: sessionId } })}>mock-context-updated</button>
        <button type="button" onClick={() => onSSEEvent?.({ type: 'session.context.updated', properties: { sessionID: 'unrelated-session' } })}>mock-other-context-updated</button>
        <button type="button" onClick={() => onSseStatusChange?.('connected')}>mock-connected</button>
        <button
          type="button"
          onClick={() => {
            void resolveReasoningEffort?.().then((level) => setResolvedReasoningEffort(level ?? 'none'));
          }}
        >
          mock-resolve-reasoning-effort
        </button>
        <button type="button" onClick={() => onSseStatusChange?.('disconnected')}>mock-disconnected</button>
        <button type="button" onClick={() => onComposerAddMenuOpenChange?.(true)}>
          mock-open-add-menu
        </button>
        {typeof composerAddMenuSlot === 'function'
          ? composerAddMenuSlot({
            closeMenu: vi.fn(),
            insertMention: (agentName) => setInput(`subagent:${agentName} `),
            insertReference: (value, kind) => {
              setInput(`${kind}:${value} `);
            },
          })
          : composerAddMenuSlot}
        {toolbarSlot}
        {centerToolbarSlot}
        {(!sessionId || welcomeProbe.forSessions) && welcomeContent ? (
          typeof welcomeContent === 'function'
            ? welcomeContent(setInput, (text, options) => sendWelcomePrompt(sessionId, text, options))
            : welcomeContent
        ) : null}
        <div data-testid="mock-chat-input">{input}</div>
        <button
          type="button"
          onClick={() => {
            void Promise.resolve(onCreateAndSend?.(
              'hello from empty session',
              [],
              agentName,
              undefined,
              undefined,
              executionMode,
            )).catch(() => {});
          }}
        >
          mock-create-and-send
        </button>
        <button
          type="button"
          onClick={() => executionMode && onExecutionModeAccepted?.(executionMode)}
        >
          mock-accept-mode
        </button>
        <button
          type="button"
          onClick={() => onSSEEvent?.({
            type: 'session.updated',
            properties: { id: 'session-1', title: 'Updated Session' },
          })}
        >
          mock-session-updated
        </button>
        <button type="button" onClick={() => onSseStatusChange?.('reconnecting')}>mock-sse-reconnecting</button>
        <button type="button" onClick={() => onSseStatusChange?.('failed')}>mock-sse-failed</button>
        <button type="button" onClick={() => onSseStatusChange?.('connected')}>mock-sse-connected</button>
        <button
          type="button"
          onClick={() => onSSEEvent?.({
            type: 'session.execution_mode.changed',
            properties: {
              sessionID: sessionId,
              executionMode: 'build',
              reason: 'plan-approved',
            },
          })}
        >
          mock-plan-approved
        </button>
      </div>
    );
  },
}));

vi.mock('@/utils/agentDisplay', () => ({
  getAgentDisplayDescription: () => 'agent-description',
  getAgentDisplayName: (agent: { name: string }) => agent.name.charAt(0).toUpperCase() + agent.name.slice(1),
  isAgentUsableInChat: (agent: { mode?: string; hidden?: boolean; delegatable?: boolean; tags?: string[] }) => (
    Boolean(agent)
    && !agent.hidden
    && !(agent.tags ?? []).includes('system')
    && (agent.mode === 'primary' || agent.delegatable !== false)
  ),
}));

vi.mock('@/utils/time', () => ({
  formatSessionDate: () => 'formatted-date',
  formatRelativeTime: vi.fn(() => '17小时前'),
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'zh-CN' },
  }),
}));

const session = {
  id: 'session-1',
  slug: 'session-1',
  projectID: 'project-1',
  effectiveProjectID: 'default',
  directory: '/tmp/project',
  title: 'Original Session',
  version: '1.0.0',
  time: {
    created: 1710000000000,
    updated: 1710000001000,
  },
  category: 'user',
};

const secondSession = {
  ...session,
  id: 'session-2',
  slug: 'session-2',
  title: 'Second Session',
};

const modelProviders = [
  { id: 'openai', name: 'OpenAI', configured: true },
  { id: 'minimax', name: 'MiniMax', configured: true },
];

const modelDefinitions = [
  {
    provider_id: 'openai',
    id: 'gpt-4o',
    name: 'GPT-4o',
    model_type: 'llm',
    source: 'predefined',
    capabilities: {},
    pricing: null,
    limits: {},
  },
  {
    provider_id: 'minimax',
    id: 'minimax-m3',
    name: 'MiniMax M3',
    model_type: 'llm',
    source: 'predefined',
    capabilities: {},
    pricing: null,
    limits: {},
  },
];

function SessionRoutes() {
  return <Routes>
    <Route path="/sessions/:sessionId?" element={<SessionPage />} />
    <Route path="*" element={<div />} />
  </Routes>;
}

function NavigationProbe() {
  const location = useLocation();
  const navigate = useNavigate();
  return <>
    <output data-testid="session-location">{location.pathname}{location.search}</output>
    <button onClick={() => navigate(-1)}>history-back</button>
    <button onClick={() => navigate(1)}>history-forward</button>
    <button onClick={() => navigate('/sessions/session-2')}>open-second</button>
    <button onClick={() => navigate('/agents')}>leave-session-page</button>
    <button onClick={() => navigate('/sessions/session-1')}>return-to-first</button>
    <button onClick={() => navigate('/sessions', { state: { skipLastSelectedSessionRestore: true } })}>start-new-session</button>
  </>;
}

// The layout keeps one pane per tab alive: leaving the sessions tab hides
// the page instead of unmounting it. These routes mirror contentRoutes.
const KEEP_ALIVE_TAB_HREFS = ['/sessions', '/agents'];
const keepAliveRoutes = [
  { path: 'sessions/:sessionId?', element: <SessionPage /> },
  { path: 'agents', element: <div data-testid="agents-page" /> },
  { path: '*', element: <div /> },
];

function KeepAliveTabs() {
  const location = useLocation();
  return (
    <KeepAlivePanes
      panes={KEEP_ALIVE_TAB_HREFS.map((href) => ({ href }))}
      activeHref={findActiveTabHref(KEEP_ALIVE_TAB_HREFS, location.pathname)}
      location={location}
      routes={keepAliveRoutes}
    />
  );
}

function renderSessionPageInKeepAliveTabs(initialEntry = '/sessions') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <NavigationProbe />
      <KeepAliveTabs />
    </MemoryRouter>,
  );
}

function sessionsPaneState() {
  return screen.getByTestId('session-chat').closest('[data-keep-alive-pane]')?.getAttribute('data-keep-alive-pane');
}

function renderSessionPage(
  initialEntry: string | { pathname: string; state?: unknown } = '/sessions',
) {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <NavigationProbe />
      <SessionRoutes />
    </MemoryRouter>,
  );
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function contextFile(resourceID: string, overrides: Partial<SessionContextFile> = {}): SessionContextFile {
  return {
    resourceID, fileKey: resourceID, displayName: `${resourceID}.md`, logicalPath: `Outputs/${resourceID}.md`,
    mimeType: 'text/markdown', status: 'ready', previewStatus: 'text', canPreview: true, isTextFile: true,
    origin: 'agent_output', section: 'outputs', sourceMessageID: `msg-${resourceID}`, ...overrides,
  };
}

function contextPage(overrides: Partial<SessionContextSnapshot> = {}): SessionContextSnapshot {
  return {
    sessionID: session.id, canManageFolders: true, hasMore: false, nextBefore: null,
    outputs: [], contextFiles: [], progress: [], roots: [], skills: [],
    counts: { total: 0, outputs: 0, contextFiles: 0, roots: 0, progress: 0 }, ...overrides,
  };
}

function skillEvent(
  tool: 'skill_load' | 'load_skill',
  status: string,
  {
    sessionID = session.id, id = 'skill-part', messageID = 'skill-message',
    input = { name: 'docx' }, error, output = '',
  }: {
    sessionID?: string; id?: string; messageID?: string;
    input?: Record<string, string>; error?: string; output?: string;
  } = {},
): SSEChatEvent {
  return {
    type: 'message.part.updated',
    properties: { part: { id, sessionID, messageID, type: 'tool', tool, state: { status, input, error, output } } },
  };
}

function emitChatEvent(event: SSEChatEvent) {
  act(() => sessionChatSSERef.current!(event));
}

async function advanceContextDebounce(ms = 250) {
  await act(async () => { vi.advanceTimersByTime(ms); });
}

describe('SessionPage session actions menu', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    initialActionProbe.enabled = false;
    welcomeProbe.forSessions = false;
    sendWelcomePrompt.mockReset().mockResolvedValue(true);
    __resetChatModelResourcesForTesting();
    sessionStatusSSEOptionsRef.current = null;
    sessionChatSSERef.current = undefined;
    contextPanelPropsRef.current = null;
    localStorage.clear();
    sessionStorage.clear();

    useSessions.mockReturnValue({
      sessions: [session],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });

    useAgents.mockReturnValue({
      agents: [],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    useProviders.mockReturnValue({
      providers: [],
      connectedIds: [],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: '', model_id: '' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: [] } });
    modelSettingsAPI.get.mockResolvedValue({ data: { reasoning_effort_options: null } });
    workflowAPI.listSummaries.mockResolvedValue({ data: [] });
    skillAPI.status.mockResolvedValue({ data: [] });
    client.get.mockResolvedValue({
      data: [{
        id: 'default',
        worktree: '/tmp/project',
        name: '默认',
        isDefault: true,
        pathStatus: 'available',
        sessionCount: 1,
      }],
    });
    hubAPI.catalog.mockResolvedValue({
      data: [{ id: 'soc-workspace', type: 'component', state: 'installed' }],
    });
    hubAPI.install.mockResolvedValue({ data: { id: 'soc-workspace' } });
    hubAPI.installStream.mockResolvedValue(undefined);

    sessionApi.update.mockResolvedValue({ ...session, title: 'Renamed Session' });
    sessionApi.moveToProject.mockResolvedValue({
      ...session,
      projectID: 'prj_labs',
      effectiveProjectID: 'prj_labs',
      directory: '/tmp/labs',
    });
    client.patch.mockResolvedValue({ data: { id: 'prj_project2', worktree: '/tmp/labs', name: 'Renamed Project' } });
    client.post.mockResolvedValue({ data: secondSession });
    sessionApi.get.mockResolvedValue(session);
    sessionApi.getContext.mockReset().mockResolvedValue(contextPage());
    sessionApi.getContextFile.mockReset().mockResolvedValue(contextFile('requested-file'));
    sessionApi.readContextFile.mockReset().mockResolvedValue({ content: 'Requested content' });
    sessionApi.addContextFolder.mockReset().mockResolvedValue({});
    sessionApi.removeContextFolder.mockReset().mockResolvedValue({});
    sessionApi.getMessages.mockResolvedValue([
      {
        info: {
          id: 'message-1',
          sessionID: session.id,
          role: 'user',
          time: { created: session.time.created },
        },
        parts: [{ id: 'part-1', type: 'text', text: 'hello export' }],
      },
    ]);
    sessionApi.archive.mockResolvedValue({ id: 'session-1', status: 'archived' });
    sessionApi.delete.mockResolvedValue(true);

    vi.stubGlobal('confirm', vi.fn(() => true));
  });

  it('orders the project picker by the activity that comes with the session pages', async () => {
    const user = userEvent.setup();
    client.get.mockResolvedValue({
      // The light project list carries schema defaults, not counts.
      data: [
        { id: 'prj_old', worktree: '/tmp/old', name: 'Old', canWrite: true, sessionCount: 0, lastActivityAt: null },
        { id: 'prj_new', worktree: '/tmp/new', name: 'New', canWrite: true, sessionCount: 0, lastActivityAt: null },
      ],
    });
    useSessions.mockReturnValue({
      ...useSessions(),
      sessions: [session],
      statsByProject: {
        prj_old: { total: 4, lastActivityAt: 10 },
        prj_new: { total: 1, lastActivityAt: 90 },
      },
    });
    renderSessionPage('/sessions/session-1');
    await waitFor(() => expect(client.get).toHaveBeenCalledWith('/api/project', expect.anything()));
    await user.click(screen.getByText('start-new-session'));
    await user.click(screen.getByRole('button', { name: 'projectPicker.title' }));
    const menu = screen.getByRole('menu', { name: 'projectPicker.title' });
    await waitFor(() => expect(within(menu).getAllByRole('menuitemradio').map((item) => item.textContent)).toEqual(
      expect.arrayContaining(['New', 'Old']),
    ));
    const names = within(menu).getAllByRole('menuitemradio').map((item) => item.textContent);
    expect(names.indexOf('New')).toBeLessThan(names.indexOf('Old'));
    // Counts come with the sessions: the project list is never asked for them.
    const projectRequests = client.get.mock.calls.filter(([url]: [string]) => url === '/api/project');
    expect(projectRequests.every(([, options]: [string, any]) => options?.params?.includeSessionStats === false)).toBe(true);
    // The page asks for the sidebar's pages, so both share one request.
    expect(useSessions).toHaveBeenLastCalledWith('', expect.objectContaining({ pageSize: 20 }));
  });

  it('consumes a legacy action once across StrictMode, back and remount', async () => {
    initialActionProbe.enabled = true;
    useSessions.mockReturnValue({ ...useSessions(), sessions: [session, secondSession] });
    const user = userEvent.setup();
    const view = render(<React.StrictMode><MemoryRouter initialEntries={['/sessions?session=session-1&message=once']}>
      <NavigationProbe /><SessionRoutes />
    </MemoryRouter></React.StrictMode>);
    await waitFor(() => expect(initialActionProbe.delivered).toHaveBeenCalledTimes(1));
    expect(initialActionProbe.delivered).toHaveBeenCalledWith('session-1', 'once');
    await user.click(screen.getByText('open-second'));
    await user.click(screen.getByText('history-back'));
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', '');
    expect(initialActionProbe.delivered).toHaveBeenCalledTimes(1);
    view.unmount();
    renderSessionPage('/sessions/session-1');
    expect(initialActionProbe.delivered).toHaveBeenCalledTimes(1);
  });

  it('keeps a new session empty after restoring an earlier session', async () => {
    localStorage.setItem('flocks:last-selected-session', 'session-1');
    sessionStorage.setItem('flocks:sessions:visited', 'true');
    const user = userEvent.setup();
    renderSessionPage();
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
    await user.click(screen.getByText('start-new-session'));
    expect(screen.getByTestId('session-location').textContent).toBe('/sessions');
    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
    await user.click(screen.getByText('history-back'));
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    await user.click(screen.getByText('history-forward'));
    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
  });

  it('does not navigate away when an earlier create-and-send request finishes', async () => {
    const request = deferred<{ data: typeof secondSession }>();
    client.post.mockImplementation((url: string) => url === '/api/session' ? request.promise : Promise.resolve({ data: {} }));
    const user = userEvent.setup();
    renderSessionPage();
    await user.click(screen.getByText('mock-create-and-send'));
    await user.click(screen.getByText('return-to-first'));
    await act(async () => { request.resolve({ data: secondSession }); await request.promise; });
    await waitFor(() => expect(client.post).toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything()));
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
  });

  describe.each(['create-and-send'] as const)('%s completion under StrictMode', (action) => {
    it.each(['stay', 'leave', 'return'] as const)('respects navigation when users %s', async (destination) => {
      const request = deferred<{ data: typeof secondSession }>();
      client.post.mockImplementation((url: string) => url === '/api/session' ? request.promise : Promise.resolve({ data: {} }));
      const user = userEvent.setup();
      render(<React.StrictMode><MemoryRouter initialEntries={['/sessions']}>
        <NavigationProbe /><SessionRoutes />
      </MemoryRouter></React.StrictMode>);
      await user.click(screen.getByText('mock-create-and-send'));
      expect(client.post).toHaveBeenCalledWith('/api/session', expect.anything());

      if (destination !== 'stay') {
        await user.click(screen.getByText('leave-session-page'));
        expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
        if (destination === 'return') {
          await user.click(screen.getByText('return-to-first'));
          expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
        }
      }
      const savedSelection = localStorage.getItem('flocks:last-selected-session');
      await act(async () => { request.resolve({ data: secondSession }); await request.promise; });
      await waitFor(() => expect(addSession).toHaveBeenCalledWith(secondSession));
      expect(action).toBe('create-and-send');
      expect(client.post).toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());
      expect(screen.getByTestId('session-location').textContent).toBe(
        destination === 'stay' ? '/sessions/session-2'
          : destination === 'leave' ? '/agents' : '/sessions/session-1',
      );
      if (destination !== 'stay') {
        expect(localStorage.getItem('flocks:last-selected-session')).toBe(savedSelection);
      }
    });
  });


  describe('inside a hidden keep-alive pane', () => {
    it('does not navigate when a create-and-send request finishes after the user switched tabs', async () => {
      const request = deferred<{ data: typeof secondSession }>();
      client.post.mockImplementation((url: string) => url === '/api/session' ? request.promise : Promise.resolve({ data: {} }));
      const user = userEvent.setup();
      renderSessionPageInKeepAliveTabs();
      await user.click(screen.getByText('mock-create-and-send'));
      expect(client.post).toHaveBeenCalledWith('/api/session', expect.anything());

      await user.click(screen.getByText('leave-session-page'));
      expect(screen.getByTestId('agents-page')).toBeInTheDocument();
      // The page is still mounted, only hidden.
      expect(sessionsPaneState()).toBe('inactive');

      await act(async () => { request.resolve({ data: secondSession }); await request.promise; });
      await waitFor(() => expect(addSession).toHaveBeenCalledWith(secondSession));
      expect(client.post).toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());
      expect(screen.getByTestId('session-location').textContent).toBe('/agents');

      // Coming back lands on the tab as it was left, not on the new session.
      await user.click(screen.getByText('history-back'));
      expect(sessionsPaneState()).toBe('active');
      expect(screen.getByTestId('session-location').textContent).toBe('/sessions');
    });

    it('defers the last-session restore until the tab is back on screen', async () => {
      localStorage.setItem('flocks:last-selected-session', 'session-1');
      sessionStorage.setItem('flocks:sessions:visited', 'true');
      useSessions.mockReturnValue({ ...useSessions(), loading: true });
      const user = userEvent.setup();
      const view = renderSessionPageInKeepAliveTabs();
      expect(screen.getByTestId('session-location').textContent).toBe('/sessions');

      await user.click(screen.getByText('leave-session-page'));
      expect(sessionsPaneState()).toBe('inactive');

      // The session list arrives while the tab is hidden.
      useSessions.mockReturnValue({ ...useSessions(), loading: false });
      view.rerender(
        <MemoryRouter initialEntries={['/sessions']}>
          <NavigationProbe />
          <KeepAliveTabs />
        </MemoryRouter>,
      );
      expect(screen.getByTestId('session-location').textContent).toBe('/agents');

      await user.click(screen.getByText('history-back'));
      await waitFor(() => expect(screen.getByTestId('session-location').textContent).toBe('/sessions/session-1'));
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    });
  });

  it('keeps a canonical URL through selection, back and forward without sending', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({ ...useSessions(), sessions: [session, secondSession] });
    renderSessionPage('/sessions/session-1');
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    await user.click(screen.getByText('open-second'));
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-2');
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-2');
    await user.click(screen.getByText('history-back'));
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    await user.click(screen.getByText('history-forward'));
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-2');
    expect(client.post).not.toHaveBeenCalled();
  });

  it('normalizes legacy links and retains only navigation parameters', async () => {
    renderSessionPage('/sessions?session=session-1&focusMessage=msg-1&message=hello&display=label');
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1?focusMessage=msg-1');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', 'hello');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-focus-message', 'msg-1');
  });

  it('never sends a conflicting query action to the path session', async () => {
    renderSessionPage('/sessions/session-1?session=session-2&message=wrong');
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', '');
    expect(toast.error).toHaveBeenCalledWith('linkTargetMismatch');
  });

  it('loads direct links independently of a slow sidebar and discards stale responses', async () => {
    const request = deferred<typeof session>();
    useSessions.mockReturnValue({ ...useSessions(), sessions: [], loading: true });
    sessionApi.get.mockImplementation((id: string) => id === session.id ? request.promise : Promise.resolve(secondSession));
    const user = userEvent.setup();
    renderSessionPage('/sessions/session-1');
    expect(sessionApi.get).toHaveBeenCalledWith('session-1');
    await user.click(screen.getByText('open-second'));
    await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-2'));
    await act(async () => { request.resolve(session); await request.promise; });
    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-2');
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-2');
  });

  it('revalidates a list-external session after navigating away and back', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [secondSession] });
    sessionApi.get.mockResolvedValueOnce(session).mockRejectedValueOnce({ response: { status: 404 } });
    const user = userEvent.setup();
    renderSessionPage('/sessions/session-1');
    await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1'));
    await user.click(screen.getByText('open-second'));
    await user.click(screen.getByText('history-back'));
    expect(await screen.findByRole('alert')).toHaveTextContent('sessionAccess.unavailable');
    expect(sessionApi.get).toHaveBeenCalledTimes(2);
    expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
  });

  it('shows a retryable network error instead of a blank composer', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [] });
    sessionApi.get.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(session);
    const user = userEvent.setup();
    renderSessionPage('/sessions/session-1');
    expect(await screen.findByRole('alert')).toHaveTextContent('sessionAccess.failed');
    expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
    await user.click(screen.getByText('sessionAccess.retry'));
    await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1'));
  });

  it('does not auto-send a legacy action to a read-only session', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [{ ...session, canWrite: false }] });
    renderSessionPage('/sessions?session=session-1&message=do-not-send');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', '');
  });

  it('renders Build by default and keeps Agent in the Add menu', async () => {
    renderSessionPage();

    await screen.findByRole('button', { name: 'executionMode.title' });
    const agentButton = screen.getByRole('button', { name: 'chat.addMenu.agent' });
    const agentIconContainer = agentButton.querySelector('svg')?.parentElement;

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
    expect(agentButton).toHaveAttribute('aria-haspopup', 'menu');
    expect(agentIconContainer).not.toHaveClass('rounded-lg', 'border', 'bg-white');
    expect(agentIconContainer?.className).not.toContain('shadow-');
  });

  it('switches between full-page trajectory and chat without remounting chat', async () => {
    renderSessionPage('/sessions?session=session-1');
    const chat = screen.getByTestId('session-chat');
    const trajectoryButton = await screen.findByRole('button', { name: 'common:trajectory.title' });
    const chatButton = screen.getByRole('button', { name: 'common:trajectory.chat' });
    expect(chatButton.compareDocumentPosition(trajectoryButton) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(trajectoryButton);
    expect(await screen.findByRole('region', { name: 'trajectory.title' })).toBeVisible();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(chat).not.toBeVisible();
    expect(trajectoryButton).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(chatButton);
    expect(screen.queryByRole('region', { name: 'trajectory.title' })).not.toBeInTheDocument();
    expect(screen.getByTestId('session-chat')).toBe(chat);
    expect(chat).toBeVisible();
    expect(chatButton).toHaveAttribute('aria-pressed', 'true');
  });

  it('opens the Session Context panel from the header', async () => {
    const user = userEvent.setup();
    renderSessionPage('/sessions?session=session-1');

    const button = await screen.findByRole('button', { name: 'context.title' });
    expect(sessionApi.getContext).not.toHaveBeenCalled();
    await user.click(button);

    expect(sessionApi.getContext).toHaveBeenCalledWith('session-1', {}, expect.any(AbortSignal));
    expect(screen.getAllByText('context.outputs').length).toBeGreaterThan(0);
    expect(screen.getAllByText('context.contextFiles').length).toBeGreaterThan(0);
  });

  it('opens requested metadata immediately when a closed panel has no snapshot yet', async () => {
    const head = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValue(head.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'mock-open-context-file' }));
    expect(await screen.findByTestId('file-preview')).toHaveTextContent('requested-file.md:Requested content');
    expect(sessionApi.getContextFile).toHaveBeenCalledWith('session-1', 'requested-file', expect.any(AbortSignal));
    expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
    await act(async () => head.resolve(contextPage()));
    expect(screen.getByTestId('file-preview')).toHaveTextContent('requested-file.md:Requested content');
  });

  it.each([
    ['text/markdown', false], ['application/pdf', false],
    ['text/markdown', true], ['application/pdf', true],
  ] as const)('keeps a closed-panel card request alive through StrictMode mount replay (%s, cached=%s)', async (mimeType, cached) => {
    const head = deferred<SessionContextSnapshot>();
    const metadata = deferred<SessionContextFile>();
    sessionApi.getContext.mockReturnValue(head.promise);
    if (cached) sessionApi.getContext.mockResolvedValueOnce(contextPage());
    sessionApi.getContextFile.mockImplementation((_sessionId: string, _id: string, signal: AbortSignal) => (
      new Promise((resolve, reject) => {
        signal.addEventListener('abort', () => reject(new Error('Canceled')), { once: true });
        metadata.promise.then(resolve, reject);
      })
    ));
    render(
      <React.StrictMode>
        <MemoryRouter initialEntries={['/sessions?session=session-1']}>
          <SessionRoutes />
        </MemoryRouter>
      </React.StrictMode>,
    );
    if (cached) {
      fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
      await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
      fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
    }
    fireEvent.click(await screen.findByRole('button', { name: 'mock-open-context-file' }));
    await waitFor(() => expect(sessionApi.getContextFile).toHaveBeenCalled());
    await act(async () => metadata.resolve(contextFile('requested-file', {
      displayName: 'earlier-file', mimeType, isTextFile: mimeType.startsWith('text/'),
    })));
    expect(await screen.findByTestId('file-preview')).toHaveTextContent('earlier-file');
    await act(async () => head.resolve(contextPage()));
    expect(screen.getByTestId('file-preview')).toHaveTextContent('earlier-file');
    expect(contextPanelPropsRef.current?.requestedResourceID).toBeNull();
    const signals = sessionApi.getContextFile.mock.calls.map((call) => call[2] as AbortSignal);
    expect(signals.some((signal) => !signal.aborted)).toBe(true);
  });

  it('coalesces refresh, SSE, and reconnect bursts into one single-flight trailing read', async () => {
    const first = deferred<SessionContextSnapshot>();
    const trailing = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValueOnce(first.promise).mockReturnValueOnce(trailing.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    const refresh = screen.getByTitle('context.refresh');
    fireEvent.click(screen.getByRole('button', { name: 'mock-connected' }));
    for (let i = 0; i < 5; i += 1) {
      fireEvent.click(refresh);
      fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
    }
    expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
    expect((sessionApi.getContext.mock.calls[0][2] as AbortSignal).aborted).toBe(false);
    await act(async () => first.resolve(contextPage({ outputs: [contextFile('initial')] })));
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    expect(contextPanelPropsRef.current?.loading).toBe(true);
    expect(screen.getByText('initial.md')).toBeInTheDocument();
    await act(async () => trailing.resolve(contextPage({ outputs: [contextFile('latest')] })));
    expect(screen.getByText('latest.md')).toBeInTheDocument();
    expect(contextPanelPropsRef.current?.loading).toBe(false);
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
  });

  it('debounces idle SSE bursts and ignores events for other sessions', async () => {
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole('button', { name: 'mock-other-context-updated' }));
      await act(async () => { vi.advanceTimersByTime(300); });
      expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
      for (let i = 0; i < 5; i += 1) fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
      await act(async () => { vi.advanceTimersByTime(249); });
      expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
      await act(async () => { vi.advanceTimersByTime(1); });
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('warns when the model refused a request as longer than its context window', async () => {
    renderSessionPage('/sessions/session-1');
    await waitFor(() => expect(sessionChatSSERef.current).toBeDefined());

    emitChatEvent({
      type: 'session.notice',
      properties: {
        sessionID: 'session-1', kind: 'context-overflow-retry', level: 'info', details: { contextWindow: 81920 },
      },
    });
    expect(toast.warning).toHaveBeenCalledWith('contextOverflowRetryTitle', 'contextOverflowRetryDescription');

    emitChatEvent({
      type: 'session.notice',
      properties: { sessionID: 'session-1', kind: 'context-overflow-retry', level: 'info', details: {} },
    });
    expect(toast.warning).toHaveBeenLastCalledWith(
      'contextOverflowRetryTitle', 'contextOverflowRetryDescriptionUnknown',
    );

    // Another session's notice, or a notice without this kind, shows nothing.
    emitChatEvent({
      type: 'session.notice',
      properties: { sessionID: 'other-session', kind: 'context-overflow-retry', details: { contextWindow: 81920 } },
    });
    emitChatEvent({
      type: 'session.notice',
      properties: { sessionID: 'session-1', kind: 'text-tool-call-retry', details: {} },
    });
    expect(toast.warning).toHaveBeenCalledTimes(2);
  });

  it.each(['skill_load', 'load_skill'] as const)('refreshes skill-only %s lifecycle events and clears retry errors', async (tool) => {
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    vi.useFakeTimers();
    try {
      let requests = 1;
      for (const status of ['pending', 'running', 'error', 'running', 'completed'] as const) {
        const error = status === 'error' ? 'Skill dependency missing' : undefined;
        const skill = {
          name: 'docx', description: null,
          status: status === 'completed' ? 'loaded' as const : status === 'error' ? 'error' as const : 'loading' as const,
          ...(error ? { error } : {}),
        };
        sessionApi.getContext.mockResolvedValueOnce(contextPage({ skills: [skill] }));
        emitChatEvent(skillEvent(tool, status, { input: tool === 'skill_load' ? { name: 'docx' } : { skill: 'docx' }, error }));
        await advanceContextDebounce(249);
        expect(sessionApi.getContext).toHaveBeenCalledTimes(requests);
        await advanceContextDebounce(1);
        requests += 1;
        expect(sessionApi.getContext).toHaveBeenCalledTimes(requests);
        expect(sessionApi.getContext).toHaveBeenLastCalledWith('session-1', {}, expect.any(AbortSignal));
        expect(contextPanelPropsRef.current?.snapshot?.skills).toEqual([skill]);
      }
      // No write/todo/context-updated or streaming-done event is needed above.
      for (let i = 0; i < 5; i += 1) emitChatEvent(skillEvent(tool, 'completed', { output: `chunk ${i}` }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(requests);
      expect(contextPanelPropsRef.current?.snapshot?.skills[0]).not.toHaveProperty('error');
    } finally {
      vi.useRealTimers();
    }
  });

  it('deduplicates skill descriptors by part, including newly available names and changed errors', async () => {
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    vi.useFakeTimers();
    try {
      emitChatEvent(skillEvent('skill_load', 'unknown'));
      const unrelated = skillEvent('skill_load', 'running');
      unrelated.properties!.part.tool = 'read';
      emitChatEvent(unrelated);
      emitChatEvent({ ...skillEvent('skill_load', 'running'), type: 'message.updated' });
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(1);

      emitChatEvent(skillEvent('skill_load', 'running', { input: {} }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      emitChatEvent(skillEvent('skill_load', 'running', { input: {}, output: 'partial' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      emitChatEvent(skillEvent('skill_load', 'running', { input: { skill: 'docx' } }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
      emitChatEvent(skillEvent('skill_load', 'running', { input: { name: 'docx' }, output: 'more' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);

      emitChatEvent(skillEvent('skill_load', 'error', { error: 'First reason' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(4);
      emitChatEvent(skillEvent('skill_load', 'error', { error: 'First reason', output: 'ignored output' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(4);
      emitChatEvent(skillEvent('skill_load', 'error', { error: 'Full reason' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(5);
      emitChatEvent(skillEvent('skill_load', 'error', { error: 'Full reason', id: 'another-part' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(6);
      emitChatEvent(skillEvent('skill_load', 'error', { error: 'Full reason', messageID: 'another-message' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(7);
    } finally {
      vi.useRealTimers();
    }
  });

  it('coalesces skill bursts into one debounced request and one dirty trailing read', async () => {
    const refresh = deferred<SessionContextSnapshot>();
    const trailing = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockResolvedValueOnce(contextPage()).mockReturnValueOnce(refresh.promise).mockReturnValueOnce(trailing.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    vi.useFakeTimers();
    try {
      emitChatEvent(skillEvent('skill_load', 'pending'));
      emitChatEvent(skillEvent('skill_load', 'running'));
      emitChatEvent(skillEvent('load_skill', 'pending', { id: 'second-part' }));
      await advanceContextDebounce(249);
      expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
      await advanceContextDebounce(1);
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      for (const status of ['error', 'running', 'completed']) {
        emitChatEvent(skillEvent('skill_load', status));
      }
      emitChatEvent(skillEvent('load_skill', 'completed', { id: 'second-part' }));
      await advanceContextDebounce(500);
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      await act(async () => refresh.resolve(contextPage({ skills: [{ name: 'docx', status: 'loading' }] })));
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
      expect(contextPanelPropsRef.current?.loading).toBe(true);
      // Repeated output-only updates during the trailing flight must not dirty it again.
      for (let i = 0; i < 5; i += 1) emitChatEvent(skillEvent('skill_load', 'completed', { output: `chunk ${i}` }));
      await act(async () => trailing.resolve(contextPage({ skills: [{ name: 'docx', status: 'loaded' }] })));
      await advanceContextDebounce(500);
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
      expect(contextPanelPropsRef.current?.loading).toBe(false);
      expect(contextPanelPropsRef.current?.snapshot?.skills).toEqual([{ name: 'docx', status: 'loaded' }]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('resets skill deduplication on close/reopen and A -> B -> A without caching foreign or stale events', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [session, secondSession] });
    sessionApi.getContext.mockImplementation((sessionId: string) => Promise.resolve(contextPage({ sessionID: sessionId })));
    renderSessionPage('/sessions?session=session-1');
    await screen.findByRole('button', { name: 'context.title' });
    const closedHandler = sessionChatSSERef.current!;
    emitChatEvent(skillEvent('skill_load', 'running'));
    expect(sessionApi.getContext).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    const firstAHandler = sessionChatSSERef.current!;
    vi.useFakeTimers();
    try {
      emitChatEvent(skillEvent('skill_load', 'running', { sessionID: 'session-2' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
      emitChatEvent(skillEvent('skill_load', 'running'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
      emitChatEvent(skillEvent('skill_load', 'running'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
      fireEvent.click(screen.getByRole('button', { name: 'context.title' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
      act(() => { closedHandler(skillEvent('skill_load', 'running')); firstAHandler(skillEvent('skill_load', 'running')); });
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
      emitChatEvent(skillEvent('skill_load', 'running'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(4);

      // A scheduled descriptor change is discarded on switch, not carried into B.
      emitChatEvent(skillEvent('skill_load', 'completed'));
      fireEvent.click(screen.getByText('open-second'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(5);
      emitChatEvent(skillEvent('skill_load', 'running'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(5);
      emitChatEvent(skillEvent('skill_load', 'running', { sessionID: 'session-2' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(6);
      fireEvent.click(screen.getByText('return-to-first'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(7);
      act(() => firstAHandler(skillEvent('skill_load', 'running')));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(7);
      emitChatEvent(skillEvent('skill_load', 'running'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(8);
      emitChatEvent(skillEvent('skill_load', 'completed'));
      fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
      await advanceContextDebounce();
      expect(sessionApi.getContext.mock.calls.map((call) => call[0])).toEqual([
        'session-1', 'session-1', 'session-1', 'session-1', 'session-2', 'session-2', 'session-1', 'session-1',
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps newer failed skill attempts above older loaded pages and refreshes retries from skill SSE alone', async () => {
    const older = deferred<SessionContextSnapshot>();
    const refresh = deferred<SessionContextSnapshot>();
    const failed = { name: 'docx', status: 'error' as const, error: 'Latest attempt failed' };
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({ hasMore: true, nextBefore: 'old-cursor', messageIDs: ['head'], skills: [failed] }))
      .mockReturnValueOnce(older.promise)
      .mockReturnValueOnce(refresh.promise)
      .mockResolvedValueOnce(contextPage({ skills: [{ name: 'docx', status: 'loaded' }] }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    emitChatEvent(skillEvent('load_skill', 'running'));
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    await act(async () => older.resolve(contextPage({ skills: [
      { name: 'docx', status: 'loaded' }, { name: 'older-skill', status: 'loaded' },
    ] })));
    expect(contextPanelPropsRef.current?.snapshot?.skills).toEqual([failed, { name: 'older-skill', status: 'loaded' }]);
    expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
    expect(sessionApi.getContext.mock.calls[2][1]).toEqual({});
    await act(async () => refresh.resolve(contextPage({ skills: [{ name: 'docx', status: 'loading' }] })));
    expect(contextPanelPropsRef.current?.snapshot?.skills[0]).toEqual({ name: 'docx', status: 'loading' });
    vi.useFakeTimers();
    try {
      emitChatEvent(skillEvent('load_skill', 'completed'));
      await advanceContextDebounce();
      expect(sessionApi.getContext).toHaveBeenCalledTimes(4);
      expect(contextPanelPropsRef.current?.snapshot?.skills).toEqual([
        { name: 'docx', status: 'loaded' }, { name: 'older-skill', status: 'loaded' },
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('cancels scheduled SSE refreshes on session switch and close', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [session, secondSession] });
    sessionApi.getContext.mockImplementation((sessionId: string) => Promise.resolve(contextPage({ sessionID: sessionId })));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    vi.useFakeTimers();
    try {
      fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
      fireEvent.click(screen.getByText('open-second'));
      await act(async () => { vi.advanceTimersByTime(300); });
      expect(sessionApi.getContext.mock.calls.map((call) => call[0])).toEqual(['session-1', 'session-2']);
      fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
      fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
      fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
      await act(async () => { vi.advanceTimersByTime(300); });
      expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('retries a dirty failed flight once and renders validation errors as strings', async () => {
    const first = deferred<SessionContextSnapshot>();
    const retry = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValueOnce(first.promise).mockReturnValueOnce(retry.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(screen.getByTitle('context.refresh'));
    await act(async () => first.reject({ response: { data: { detail: [{ msg: 'Invalid cursor' }] } } }));
    expect(screen.getByText('Invalid cursor')).toBeInTheDocument();
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    await act(async () => retry.resolve(contextPage({ outputs: [contextFile('recovered')] })));
    expect(screen.getByText('recovered.md')).toBeInTheDocument();
    expect(screen.queryByText('Invalid cursor')).not.toBeInTheDocument();
    expect(contextPanelPropsRef.current?.loading).toBe(false);
  });

  it('isolates A -> B -> A requests and rejects stale refresh callbacks without invalidating B', async () => {
    useSessions.mockReturnValue({ ...useSessions(), sessions: [session, secondSession] });
    const firstA = deferred<SessionContextSnapshot>();
    const b = deferred<SessionContextSnapshot>();
    const latestA = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValueOnce(firstA.promise).mockReturnValueOnce(b.promise).mockReturnValueOnce(latestA.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    const staleRefresh = contextPanelPropsRef.current!.onRefresh;
    const firstSignal = sessionApi.getContext.mock.calls[0][2] as AbortSignal;
    fireEvent.click(screen.getByText('open-second'));
    await waitFor(() => expect(sessionApi.getContext).toHaveBeenCalledTimes(2));
    const bSignal = sessionApi.getContext.mock.calls[1][2] as AbortSignal;
    expect(firstSignal.aborted).toBe(true);
    await act(async () => { await staleRefresh(); });
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    expect(bSignal.aborted).toBe(false);
    await act(async () => b.resolve(contextPage({ sessionID: 'session-2', outputs: [contextFile('B')] })));
    expect(screen.getByText('B.md')).toBeInTheDocument();
    fireEvent.click(screen.getByText('return-to-first'));
    await waitFor(() => expect(sessionApi.getContext).toHaveBeenCalledTimes(3));
    await act(async () => { await staleRefresh(); });
    expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
    await act(async () => latestA.resolve(contextPage({ outputs: [contextFile('latest-A')] })));
    await act(async () => firstA.resolve(contextPage({ outputs: [contextFile('stale-A')] })));
    expect(screen.getByText('latest-A.md')).toBeInTheDocument();
    expect(screen.queryByText('stale-A.md')).not.toBeInTheDocument();
    expect(screen.queryByText('B.md')).not.toBeInTheDocument();
    expect(contextPanelPropsRef.current?.loading).toBe(false);
  });

  it('aborts a dirty request on close and ignores stale callbacks after reopening', async () => {
    const old = deferred<SessionContextSnapshot>();
    const reopened = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValueOnce(old.promise).mockReturnValueOnce(reopened.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    const staleRefresh = contextPanelPropsRef.current!.onRefresh;
    fireEvent.click(screen.getByTitle('context.refresh'));
    fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
    expect((sessionApi.getContext.mock.calls[0][2] as AbortSignal).aborted).toBe(true);
    await act(async () => { await staleRefresh(); });
    expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(sessionApi.getContext).toHaveBeenCalledTimes(2));
    await act(async () => { await staleRefresh(); old.reject(new Error('Stale close error')); });
    expect((sessionApi.getContext.mock.calls[1][2] as AbortSignal).aborted).toBe(false);
    expect(contextPanelPropsRef.current?.loading).toBe(true);
    expect(screen.queryByText('Stale close error')).not.toBeInTheDocument();
    await act(async () => reopened.resolve(contextPage({ outputs: [contextFile('reopened')] })));
    expect(screen.getByText('reopened.md')).toBeInTheDocument();
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
  });

  it('cancels context requests on unmount and does not let retained callbacks restart them', async () => {
    const pending = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockReturnValue(pending.promise);
    const view = renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    const staleRefresh = contextPanelPropsRef.current!.onRefresh;
    const signal = sessionApi.getContext.mock.calls[0][2] as AbortSignal;
    view.unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => { await staleRefresh(); pending.resolve(contextPage()); });
    expect(sessionApi.getContext).toHaveBeenCalledTimes(1);
  });

  it('serializes older pages with refresh and retains history, stable identities, and latest state', async () => {
    const older = deferred<SessionContextSnapshot>();
    const refresh = deferred<SessionContextSnapshot>();
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        hasMore: true, nextBefore: 'cursor-1', messageIDs: ['msg-head'],
        outputs: [contextFile('new', { fileKey: 'same-file' }), contextFile('legacy', { fileKey: '' })],
        progress: [{ id: 'todo', content: 'Latest progress', status: 'in_progress' }],
        skills: [{ name: 'docx', status: 'loaded', description: 'Latest skill' }],
      }))
      .mockReturnValueOnce(older.promise)
      .mockReturnValueOnce(refresh.promise)
      .mockResolvedValueOnce(contextPage({ outputs: [contextFile('oldest')], hasMore: false, nextBefore: null }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    expect(sessionApi.getContext.mock.calls[1][1]).toEqual({ before: 'cursor-1' });
    fireEvent.click(screen.getByTitle('context.refresh'));
    fireEvent.click(screen.getByRole('button', { name: 'mock-context-updated' }));
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    await act(async () => older.resolve(contextPage({
      hasMore: true, nextBefore: 'cursor-2',
      outputs: [contextFile('historic'), contextFile('legacy', { fileKey: '', displayName: 'stale-legacy.md' })],
      contextFiles: [contextFile('stale', { fileKey: 'same-file', section: 'context' })],
      progress: [{ id: 'todo', content: 'Old progress', status: 'pending' }],
      skills: [{ name: 'docx', status: 'loading', description: 'Old skill' }, { name: 'older-skill', status: 'loaded' }],
    })));
    expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
    expect(sessionApi.getContext.mock.calls[2][1]).toEqual({});
    expect(screen.getByText('new.md')).toBeInTheDocument();
    expect(screen.getByText('historic.md')).toBeInTheDocument();
    expect(screen.queryByText('stale.md')).not.toBeInTheDocument();
    expect(screen.queryByText('stale-legacy.md')).not.toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.progress[0].content).toBe('Latest progress');
    expect(contextPanelPropsRef.current?.snapshot?.skills.find((skill) => skill.name === 'docx')?.description).toBe('Latest skill');
    await act(async () => refresh.resolve(contextPage({
      hasMore: true, nextBefore: 'new-head-cursor', messageIDs: ['msg-head', 'msg-fresh'],
      outputs: [contextFile('updated', { fileKey: 'same-file' }), contextFile('fresh')],
      progress: [{ id: 'todo', content: 'Refreshed progress', status: 'completed' }],
      skills: [{ name: 'docx', status: 'loaded', description: 'Refreshed skill' }],
    })));
    expect(screen.getByText('updated.md')).toBeInTheDocument();
    expect(screen.getByText('historic.md')).toBeInTheDocument();
    expect(screen.getByText('legacy.md')).toBeInTheDocument();
    expect(screen.queryByText('new.md')).not.toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.nextBefore).toBe('cursor-2');
    expect(contextPanelPropsRef.current?.snapshot?.skills).toHaveLength(2);
    expect(contextPanelPropsRef.current?.snapshot?.progress[0].content).toBe('Refreshed progress');
    fireEvent.click(screen.getByRole('button', { name: 'context.loadEarlier' }));
    await screen.findByText('oldest.md');
    expect(sessionApi.getContext.mock.calls[3][1]).toEqual({ before: 'cursor-2' });
    expect(screen.getByText('historic.md')).toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.hasMore).toBe(false);
    expect(screen.queryByRole('button', { name: 'context.loadEarlier' })).not.toBeInTheDocument();
  });

  it('reconciles deleted and replaced files in a refreshed message while preserving older history', async () => {
    const renamed = contextFile('renamed', { fileKey: 'old-path', displayName: 'old-name.md', sourceMessageID: 'msg-head' });
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-head'], hasMore: true, nextBefore: 'msg-head',
        outputs: [contextFile('deleted-output', { sourceMessageID: 'msg-head' }), renamed],
        contextFiles: [contextFile('deleted-upload', { section: 'context', origin: 'user_upload', sourceMessageID: 'msg-head' })],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-old'], outputs: [contextFile('historical', { sourceMessageID: 'msg-old' })],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-head'], hasMore: true, nextBefore: 'msg-head',
        outputs: [{ ...renamed, fileKey: 'new-path', displayName: 'new-name.md' }],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    await screen.findByText('historical.md');
    fireEvent.click(screen.getByTitle('context.refresh'));
    await screen.findByText('new-name.md');
    expect(screen.queryByText('deleted-output.md')).not.toBeInTheDocument();
    expect(screen.queryByText('deleted-upload.md')).not.toBeInTheDocument();
    expect(screen.queryByText('old-name.md')).not.toBeInTheDocument();
    expect(screen.getByText('historical.md')).toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.counts).toEqual({
      total: 2, outputs: 2, contextFiles: 0, roots: 0, progress: 0,
    });
  });

  it('reconciles a reloaded historical interval without dropping newer files', async () => {
    const newer = contextFile('newer', { sourceMessageID: 'msg-new' });
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({ messageIDs: ['msg-new'], hasMore: true, nextBefore: 'msg-new', outputs: [newer] }))
      .mockResolvedValueOnce(contextPage({ messageIDs: ['msg-old'], outputs: [contextFile('removed-old', { sourceMessageID: 'msg-old' })] }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-latest'], hasMore: true, nextBefore: 'msg-latest',
        outputs: [contextFile('latest', { sourceMessageID: 'msg-latest' })],
      }))
      .mockResolvedValueOnce(contextPage({ messageIDs: ['msg-new', 'msg-old'], outputs: [newer] }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    await screen.findByText('removed-old.md');
    fireEvent.click(screen.getByTitle('context.refresh'));
    await screen.findByText('latest.md');
    fireEvent.click(screen.getByRole('button', { name: 'context.loadEarlier' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    expect(screen.queryByText('removed-old.md')).not.toBeInTheDocument();
    expect(screen.getByText('newer.md')).toBeInTheDocument();
    expect(screen.getByText('latest.md')).toBeInTheDocument();
  });

  it.each([false, true])('replaces cached files and pagination when a refreshed head covers all remaining messages (empty=%s)', async (empty) => {
    const retained = contextFile('retained', { sourceMessageID: 'msg-retained' });
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-deleted', 'msg-retained'], hasMore: true, nextBefore: 'msg-deleted',
        outputs: [contextFile('deleted-message', { sourceMessageID: 'msg-deleted' }), retained],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: empty ? [] : ['msg-retained'], outputs: empty ? [] : [retained],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await screen.findByText('deleted-message.md');
    fireEvent.click(screen.getByTitle('context.refresh'));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    expect(contextPanelPropsRef.current?.snapshot?.outputs).toEqual(empty ? [] : [retained]);
    expect(contextPanelPropsRef.current?.snapshot?.hasMore).toBe(false);
    expect(contextPanelPropsRef.current?.snapshot?.nextBefore).toBeNull();
    expect(screen.queryByRole('button', { name: 'context.loadEarlier' })).not.toBeInTheDocument();
  });

  it.each([0, 1, 3])('counts %s Todo items as at most one Progress resource', async (count) => {
    sessionApi.getContext.mockResolvedValue(contextPage({
      outputs: [contextFile('output')],
      contextFiles: [contextFile('upload', { section: 'context', origin: 'user_upload' })],
      roots: [{ id: 'project', kind: 'project', displayName: 'Project', status: 'available' }],
      progressKnown: true,
      progress: Array.from({ length: count }, (_, index) => ({ id: `todo-${index}`, content: `Task ${index}`, status: 'pending' as const })),
    }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await screen.findByText('output.md');
    expect(contextPanelPropsRef.current?.snapshot?.counts).toEqual({
      total: 3 + Number(count > 0), outputs: 1, contextFiles: 1, roots: 1, progress: Number(count > 0),
    });
    expect(contextPanelPropsRef.current?.snapshot?.progress).toHaveLength(count);
  });

  it.each([null, 'previous-cursor'])('reopens pagination across disjoint head pages after the previous boundary %s', async (previousCursor) => {
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-1'], hasMore: previousCursor !== null, nextBefore: previousCursor,
        outputs: [contextFile('first')],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: Array.from({ length: 100 }, (_, index) => `msg-${index + 3}`),
        hasMore: true, nextBefore: 'msg-3', outputs: [contextFile('latest')],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-1', 'msg-2'], outputs: [contextFile('gap'), contextFile('first')],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await screen.findByText('first.md');
    fireEvent.click(screen.getByRole('button', { name: 'context.close' }));
    fireEvent.click(screen.getByRole('button', { name: 'context.title' }));
    await screen.findByText('latest.md');
    expect(screen.getByText('first.md')).toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.nextBefore).toBe('msg-3');
    fireEvent.click(screen.getByRole('button', { name: 'context.loadEarlier' }));
    await screen.findByText('gap.md');
    expect(sessionApi.getContext.mock.calls[2][1]).toEqual({ before: 'msg-3' });
    expect(contextPanelPropsRef.current?.snapshot?.outputs).toHaveLength(3);
    expect(screen.queryByRole('button', { name: 'context.loadEarlier' })).not.toBeInTheDocument();
  });

  it('replaces a retained old file with a newer revision loaded from a previously missed interval', async () => {
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-1'], outputs: [contextFile('old-revision', { fileKey: 'report', createdAt: 1 })],
      }))
      .mockResolvedValueOnce(contextPage({ messageIDs: ['msg-102'], hasMore: true, nextBefore: 'msg-3' }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-1', 'msg-2'],
        outputs: [contextFile('new-revision', { fileKey: 'report', createdAt: 2 })],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await screen.findByText('old-revision.md');
    fireEvent.click(screen.getByTitle('context.refresh'));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    await screen.findByText('new-revision.md');
    expect(screen.queryByText('old-revision.md')).not.toBeInTheDocument();
    expect(contextPanelPropsRef.current?.snapshot?.outputs).toHaveLength(1);
  });

  it('honors an explicitly cleared Progress on refresh and does not revive it from older pages', async () => {
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-2'], hasMore: true, nextBefore: 'msg-2', progressKnown: true,
        progress: [{ id: 'todo', content: 'Previous task', status: 'in_progress' }],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-2', 'msg-3'], hasMore: true, nextBefore: 'msg-2', progressKnown: true, progress: [],
      }))
      .mockResolvedValueOnce(contextPage({
        messageIDs: ['msg-1'], progressKnown: true,
        progress: [{ id: 'todo', content: 'Previous task', status: 'pending' }],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.snapshot?.progress).toHaveLength(1));
    fireEvent.click(screen.getByTitle('context.refresh'));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    expect(contextPanelPropsRef.current?.snapshot?.progress).toEqual([]);
    expect(contextPanelPropsRef.current?.snapshot?.progressKnown).toBe(true);
    fireEvent.click(screen.getByRole('button', { name: 'context.loadEarlier' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.loading).toBe(false));
    expect(contextPanelPropsRef.current?.snapshot?.progress).toEqual([]);
    expect(sessionApi.getContext).toHaveBeenCalledTimes(3);
  });

  it('fills Progress from history only when the newer page has no known Todo state', async () => {
    sessionApi.getContext
      .mockResolvedValueOnce(contextPage({ hasMore: true, nextBefore: 'msg-2', progressKnown: false }))
      .mockResolvedValueOnce(contextPage({
        progressKnown: true, progress: [{ id: 'todo', content: 'Historical task', status: 'pending' }],
      }));
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    await waitFor(() => expect(contextPanelPropsRef.current?.snapshot?.progress).toHaveLength(1));
    expect(contextPanelPropsRef.current?.snapshot?.progressKnown).toBe(true);
  });

  it('keeps an empty history page pageable and prevents duplicate load-more requests', async () => {
    const older = deferred<SessionContextSnapshot>();
    sessionApi.getContext.mockResolvedValueOnce(contextPage({ hasMore: true, nextBefore: 'empty-cursor' })).mockReturnValueOnce(older.promise);
    renderSessionPage('/sessions?session=session-1');
    fireEvent.click(await screen.findByRole('button', { name: 'context.title' }));
    fireEvent.click(await screen.findByRole('button', { name: 'context.loadEarlier' }));
    act(() => { void contextPanelPropsRef.current?.onLoadMore?.(); });
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
    await act(async () => older.resolve(contextPage({ hasMore: true, nextBefore: 'next-empty-cursor' })));
    expect(screen.getByRole('button', { name: 'context.loadEarlier' })).toBeEnabled();
    expect(contextPanelPropsRef.current?.snapshot?.nextBefore).toBe('next-empty-cursor');
    expect(sessionApi.getContext).toHaveBeenCalledTimes(2);
  });

  it('shows full execution-mode titles in a portaled menu and preserves dismissal', async () => {
    const user = userEvent.setup();
    renderSessionPage();

    const trigger = await screen.findByRole('button', { name: 'executionMode.title' });
    await user.click(trigger);
    const menu = screen.getByRole('menu', { name: 'executionMode.title' });
    const plan = within(menu).getByRole('menuitemradio', { name: /executionMode.options.plan.label/ });

    expect(menu.parentElement).toBe(document.body);
    expect(menu).toHaveAttribute('data-execution-mode-selector');
    expect(menu).toHaveStyle({ width: '520px' });
    await user.hover(plan);
    expect(plan).toHaveAttribute('title', 'executionMode.options.plan.label\nexecutionMode.options.plan.description');
    expect(plan).toHaveAttribute('aria-checked', 'false');
    await user.click(plan);
    expect(screen.queryByRole('menu', { name: 'executionMode.title' })).not.toBeInTheDocument();
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan');

    await user.click(trigger);
    expect(screen.getByRole('menuitemradio', { name: /executionMode.options.plan.label/ })).toHaveAttribute('aria-checked', 'true');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu', { name: 'executionMode.title' })).not.toBeInTheDocument();
    await user.click(trigger);
    await user.click(document.body);
    expect(screen.queryByRole('menu', { name: 'executionMode.title' })).not.toBeInTheDocument();
  });

  it('uses the same width for execution and model menus with full hover text', async () => {
    const user = userEvent.setup();
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });
    client.get.mockImplementation(() => Promise.resolve({
      data: [{ id: 'default', worktree: '/tmp/project', name: '默认', isDefault: true, pathStatus: 'available', sessionCount: 1 }],
    }));
    renderSessionPage();

    await user.click(await screen.findByRole('button', { name: 'executionMode.title' }));
    const executionMenu = screen.getByRole('menu', { name: 'executionMode.title' });
    const menuWidth = executionMenu.style.width;
    expect(menuWidth).toBe('520px');
    await user.click(document.body);

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    const modelMenu = screen.getByText('modelPicker.title').closest('[data-model-selector]') as HTMLElement;
    expect(modelMenu.parentElement).toBe(document.body);
    expect(modelMenu.style.width).toBe(menuWidth);
    expect(within(modelMenu).getByText('OpenAI')).toHaveAttribute('title', 'OpenAI');
    expect(within(modelMenu).getByText('modelPicker.hint')).toHaveAttribute('title', 'modelPicker.hint');
    const modelOption = within(modelMenu).getByRole('button', { name: /MiniMax M3/i });
    await user.hover(modelOption);
    expect(modelOption.getAttribute('title')).toContain('MiniMax M3\nMiniMax / minimax-m3');
    const info = modelOption.querySelector('.lucide-info')?.parentElement;
    expect(info).not.toBeNull();
    await user.hover(info as HTMLElement);
    expect(screen.getByRole('tooltip')).toHaveTextContent('MiniMax M3');
    expect(within(modelMenu).getByRole('button', { name: 'modelPicker.addModel' })).toBeInTheDocument();
    await user.click(document.body);
    expect(screen.queryByText('modelPicker.title')).not.toBeInTheDocument();
  });

  it.each([
    ['GPT-4o', 'modelPicker.addModel', '/models'],
  ])('keeps navigation from the %s popup working', async (triggerName, actionName, destination) => {
    const user = userEvent.setup();
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });
    client.get.mockImplementation(() => Promise.resolve({
      data: [{ id: 'default', worktree: '/tmp/project', name: '默认', isDefault: true, pathStatus: 'available', sessionCount: 1 }],
    }));
    function LocationProbe() {
      return <output data-testid="location">{useLocation().pathname}</output>;
    }
    render(
      <MemoryRouter initialEntries={['/sessions']}>
        <SessionRoutes />
        <LocationProbe />
      </MemoryRouter>,
    );

    await user.click(await screen.findByRole('button', { name: triggerName }));
    await user.click(await screen.findByRole('button', { name: actionName }));
    expect(screen.getByTestId('location')).toHaveTextContent(destination);
    expect(screen.queryByRole('button', { name: actionName })).not.toBeInTheDocument();
  });

  it('persists Plan per session', async () => {
    const user = userEvent.setup();
    renderSessionPage('/sessions?session=session-1');

    const modeButton = await screen.findByRole('button', { name: 'executionMode.title' });
    await user.click(modeButton);
    await user.click(screen.getByRole('menuitemradio', {
      name: /executionMode.options.plan.label/,
    }));

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan');
    expect(localStorage.getItem('flocks:session-execution-mode:session-1')).toBe('plan');
  });

  it('restores a persisted session execution mode', async () => {
    localStorage.setItem('flocks:session-execution-mode:session-1', 'plan');
    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan');
    });
  });

  it('switches an approved Plan to Build from the session event', async () => {
    const user = userEvent.setup();
    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: 'executionMode.title' }));
    await user.click(screen.getByRole('menuitemradio', {
      name: /executionMode.options.plan.label/,
    }));
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan');

    await user.click(screen.getByRole('button', { name: 'mock-plan-approved' }));

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
    expect(localStorage.getItem('flocks:session-execution-mode:session-1')).toBeNull();
  });

  it('resets Goal to Build after the prompt is accepted', async () => {
    const user = userEvent.setup();
    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: 'executionMode.title' }));
    await user.click(screen.getByRole('menuitemradio', {
      name: /executionMode.options.goal.label/,
    }));
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'goal');

    await user.click(screen.getByRole('button', { name: 'mock-accept-mode' }));

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
    expect(localStorage.getItem('flocks:session-execution-mode:session-1')).toBeNull();
  });

  it('creates BTW lazily, runs session initialization, and reuses the created main after failure', async () => {
    const user = userEvent.setup();
    const initialized: string[] = [];
    function StartHook({ context }: { context: Record<string, unknown> }) {
      const register = context.onSessionStart as (hook: SessionStartHook) => () => void;
      React.useEffect(() => register(() => async id => { initialized.push(id); }), [register]);
      return <output data-testid="btw-start-hook" />;
    }
    extensionRegistry.slots = [{ id: 'btw-start', slot: 'session.settings', component: StartHook }];
    __resetExtensionSlotCacheForTesting();
    let fail = true;
    sessionApi.get.mockImplementation(async id => id === secondSession.id ? secondSession : session);
    client.post.mockImplementation(async (url: string) => {
      if (url === '/api/session') return { data: secondSession };
      if (url.endsWith('/command')) {
        expect(initialized).toEqual([secondSession.id]);
        if (fail) { fail = false; throw new Error('btw failed'); }
        return { data: { sessionID: 'side-1', action: 'btw' } };
      }
      return { data: {} };
    });
    try {
      renderSessionPage();
      await screen.findByTestId('btw-start-hook');
      expect(screen.getByRole('button', { name: 'chat.control.openBtw' })).toBeEnabled();
      expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
      await user.click(screen.getByRole('button', { name: 'chat.control.openBtw' }));
      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('chat.control.failed', 'btw failed'));
      await user.click(screen.getByRole('button', { name: 'chat.control.openBtw' }));
      expect(await screen.findByRole('dialog', { name: 'BTW' })).toHaveAttribute('data-session-id', 'side-1');
      expect(client.post.mock.calls.filter(([url]) => url === '/api/session')).toHaveLength(1);
      await user.click(screen.getByText('close-btw'));
      const requests = client.post.mock.calls.length;
      await user.click(screen.getByRole('button', { name: 'chat.control.openBtw' }));
      expect(client.post.mock.calls).toHaveLength(requests);
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('uses the shared BTW opener for an existing session command with the selected model', async () => {
    const user = userEvent.setup();
    client.post.mockResolvedValue({ data: { sessionID: 'side-1', action: 'btw' } });
    renderSessionPage('/sessions?session=session-1');
    await user.click(await screen.findByText('mock-btw-command'));
    expect(await screen.findByRole('dialog', { name: 'BTW' })).toBeInTheDocument();
    expect(client.post).toHaveBeenCalledWith('/api/session/session-1/command', expect.objectContaining({ command: 'btw', arguments: 'follow-up', agent: 'rex' }));
    expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
  });

  it('promotes a draft Plan mode when the first message creates a session', async () => {
    const user = userEvent.setup();
    renderSessionPage();

    await user.click(await screen.findByRole('button', { name: 'executionMode.title' }));
    await user.click(screen.getByRole('menuitemradio', {
      name: /executionMode.options.plan.label/,
    }));
    await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({ executionMode: 'plan' }),
      );
    });
    expect(localStorage.getItem('flocks:session-execution-mode:session-2')).toBe('plan');
    expect(localStorage.getItem('flocks:session-execution-mode:draft')).toBeNull();
  });

  it('runs the work a session.settings extension registered before a new session’s first prompt', async () => {
    const user = userEvent.setup();
    const started = deferred<void>();
    const seen: string[] = [];
    function StartHook({ context }: { context: Record<string, unknown> }) {
      const register = context.onSessionStart as (hook: SessionStartHook) => () => void;
      React.useEffect(() => register(() => async (sessionId) => {
        seen.push(sessionId);
        await started.promise;
      }), [register]);
      return <output data-testid="session-settings-slot">{String(context.sessionId ?? 'draft')}</output>;
    }
    extensionRegistry.slots = [{ id: 'test-session-start', slot: 'session.settings', component: StartHook }];
    __resetExtensionSlotCacheForTesting();
    try {
      renderSessionPage();
      expect(await screen.findByTestId('session-settings-slot')).toHaveTextContent('draft');
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

      await waitFor(() => expect(seen).toEqual(['session-2']));
      expect(client.post).not.toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());

      started.resolve();
      await waitFor(() => {
        expect(client.post).toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());
      });
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('does not send a new session’s first prompt when a session.settings extension refuses it', async () => {
    const user = userEvent.setup();
    function RefusingHook({ context }: { context: Record<string, unknown> }) {
      const register = context.onSessionStart as (hook: SessionStartHook) => () => void;
      React.useEffect(() => register(() => async () => {
        throw new Error('settings rejected');
      }), [register]);
      return null;
    }
    extensionRegistry.slots = [{ id: 'test-session-refuse', slot: 'session.settings', component: RefusingHook }];
    __resetExtensionSlotCacheForTesting();
    try {
      renderSessionPage();
      await user.click(await screen.findByRole('button', { name: 'mock-create-and-send' }));

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('chat.sendFailed', 'settings rejected'));
      expect(client.post).not.toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('takes what a session.settings extension needs when the first message is sent, before the session exists', async () => {
    const request = deferred<{ data: typeof secondSession }>();
    client.post.mockImplementation((url: string) => url === '/api/session' ? request.promise : Promise.resolve({ data: {} }));
    const user = userEvent.setup();
    const ran: Array<[string, string]> = [];
    function PickedAtSend({ context }: { context: Record<string, unknown> }) {
      const register = context.onSessionStart as (hook: SessionStartHook) => () => void;
      const shownRef = React.useRef('draft');
      shownRef.current = String(context.sessionId ?? 'draft');
      React.useEffect(() => register(() => {
        const picked = shownRef.current;
        return async (sessionId) => { ran.push([picked, sessionId]); };
      }), [register]);
      return <output data-testid="session-settings-slot">{shownRef.current}</output>;
    }
    extensionRegistry.slots = [{ id: 'test-session-picked', slot: 'session.settings', component: PickedAtSend }];
    __resetExtensionSlotCacheForTesting();
    try {
      renderSessionPage();
      expect(await screen.findByTestId('session-settings-slot')).toHaveTextContent('draft');
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      expect(client.post).toHaveBeenCalledWith('/api/session', expect.anything());
      // Another session is opened while this one is being created.
      await user.click(screen.getByText('return-to-first'));
      expect(await screen.findByTestId('session-settings-slot')).toHaveTextContent('session-1');

      await act(async () => { request.resolve({ data: secondSession }); await request.promise; });
      await waitFor(() => {
        expect(client.post).toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());
      });
      expect(ran).toEqual([['draft', 'session-2']]);
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('still prepares a new session when the extension went away while it was being created', async () => {
    const request = deferred<{ data: typeof secondSession }>();
    const user = userEvent.setup();
    const order: string[] = [];
    function GoneHook({ context }: { context: Record<string, unknown> }) {
      const register = context.onSessionStart as (hook: SessionStartHook) => () => void;
      React.useEffect(() => register(() => async (sessionId) => { order.push(`prepared ${sessionId}`); }), [register]);
      return <output data-testid="session-settings-slot" />;
    }
    extensionRegistry.slots = [{ id: 'test-session-gone', slot: 'session.settings', component: GoneHook }];
    __resetExtensionSlotCacheForTesting();
    client.post.mockImplementation((url: string) => {
      if (url === '/api/session') return request.promise;
      if (url.endsWith('/prompt_async')) order.push(`prompt ${url}`);
      return Promise.resolve({ data: {} });
    });
    try {
      renderSessionPage();
      expect(await screen.findByTestId('session-settings-slot')).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      // Leaving the page unmounts the extension, which withdraws its hook.
      await user.click(screen.getByText('leave-session-page'));
      expect(screen.queryByTestId('session-settings-slot')).not.toBeInTheDocument();

      await act(async () => { request.resolve({ data: secondSession }); await request.promise; });
      await waitFor(() => expect(order).toEqual([
        'prepared session-2',
        'prompt /api/session/session-2/prompt_async',
      ]));
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('hands the selected session to session.settings extensions', async () => {
    function SessionProbe({ context }: { context: Record<string, unknown> }) {
      return <output data-testid="session-settings-slot">{String(context.sessionId ?? 'draft')}</output>;
    }
    extensionRegistry.slots = [{ id: 'test-session-probe', slot: 'session.settings', component: SessionProbe }];
    __resetExtensionSlotCacheForTesting();
    try {
      renderSessionPage('/sessions?session=session-1');
      expect(await screen.findByTestId('session-settings-slot')).toHaveTextContent('session-1');
    } finally {
      extensionRegistry.slots = [];
      __resetExtensionSlotCacheForTesting();
    }
  });

  it('keeps the first new-session message optimistic with the persisted message id', async () => {
    const user = userEvent.setup();
    renderSessionPage();

    await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({ messageID: expect.stringMatching(/^msg_/) }),
      );
    });

    const promptCall = client.post.mock.calls.find(
      ([url]) => url === '/api/session/session-2/prompt_async',
    );
    const messageId = promptCall?.[1]?.messageID;
    const chat = screen.getByTestId('session-chat');
    expect(chat).toHaveAttribute('data-optimistic-id', messageId);
    expect(chat).toHaveAttribute('data-optimistic-text', 'hello from empty session');
  });

  it('does not switch sessions or leave an optimistic message when the first send fails', async () => {
    const user = userEvent.setup();
    client.post.mockImplementation((url: string) => {
      if (url === '/api/session') return Promise.resolve({ data: secondSession });
      if (url === '/api/session/session-2/prompt_async') {
        return Promise.reject(new Error('prompt rejected'));
      }
      return Promise.resolve({ data: {} });
    });
    renderSessionPage();

    await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith('chat.sendFailed', 'prompt rejected');
    });
    const chat = screen.getByTestId('session-chat');
    expect(chat).toHaveTextContent('no-session');
    expect(chat).toHaveAttribute('data-optimistic-id', '');
    expect(addSession).not.toHaveBeenCalled();
  });

  it('coalesces bursty session.updated events into one sidebar refetch', () => {
    vi.useFakeTimers();
    const clock = vi.spyOn(performance, 'now').mockReturnValue(4242);
    try {
      renderSessionPage();

      const emitSessionUpdated = screen.getByRole('button', { name: 'mock-session-updated' });
      act(() => {
        emitSessionUpdated.click();
        emitSessionUpdated.click();
      });
      clock.mockReturnValue(4742);

      expect(updateSessionTitle).toHaveBeenCalledTimes(2);
      expect(refetchSessions).not.toHaveBeenCalled();

      act(() => {
        vi.advanceTimersByTime(499);
      });
      expect(refetchSessions).not.toHaveBeenCalled();

      act(() => {
        vi.advanceTimersByTime(1);
      });
      expect(refetchSessions).toHaveBeenCalledTimes(1);
      // As fresh as the events: the sidebar's refresh for them can serve this one,
      // and no view opening after them reuses a list read before.
      expect(refetchSessions).toHaveBeenCalledWith({ freshAfter: 4242 });
      expect(vi.mocked(noteSessionListChange)).toHaveBeenCalledWith(4242);
    } finally {
      clock.mockRestore();
      vi.useRealTimers();
    }
  });

  it('does not auto-attach any session on first load without history', () => {
    renderSessionPage();

    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
  });

  it('passes URL display text as an instruction label for initial session messages', async () => {
    const message = 'Create a SOC custom page with the scoped workspace constraints.';
    const display = '创建 SOC 自定义页面';

    renderSessionPage(`/sessions?session=session-1&message=${encodeURIComponent(message)}&display=${encodeURIComponent(display)}`);

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', message);
    });
    expect(screen.getByTestId('session-chat')).toHaveAttribute(
      'data-initial-display',
      '@@flocks-instruction:创建 SOC 自定义页面',
    );
  });

  it('passes URL focusMessage to chat without treating it as an initial message', async () => {
    renderSessionPage('/sessions?session=session-1&focusMessage=message-42');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-focus-message', 'message-42');
    });
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', '');
  });

  it('starts SOC alert operations setup when the component is already installed', async () => {
    const user = userEvent.setup();

    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'welcome.alertOperations' }));

    await waitFor(() => {
      expect(hubAPI.catalog).toHaveBeenCalledWith({ type: 'component', q: 'soc-workspace' });
    });
    expect(hubAPI.install).not.toHaveBeenCalled();
    expect(hubAPI.installStream).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({
          displayText: '@@flocks-instruction:welcome.alertOperations',
          parts: expect.arrayContaining([
            expect.objectContaining({
              text: 'welcome.alertOperationsSuggestion',
              type: 'text',
            }),
          ]),
        }),
      );
    });
    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute(
        'data-optimistic-text',
        'welcome.alertOperationsSuggestion',
      );
      expect(screen.getByTestId('session-chat')).toHaveAttribute(
        'data-optimistic-display',
        '@@flocks-instruction:welcome.alertOperations',
      );
    });
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('');
  });

  it('starts alert operations in the existing empty session without creating or moving a session', async () => {
    welcomeProbe.forSessions = true;
    renderSessionPage('/sessions/session-1');
    await userEvent.setup().click(await screen.findByRole('button', { name: 'welcome.alertOperations' }));
    await waitFor(() => expect(sendWelcomePrompt).toHaveBeenCalledWith(
      'session-1', 'welcome.alertOperationsSuggestion',
      { displayText: '@@flocks-instruction:welcome.alertOperations' },
    ));
    expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
    expect(sessionApi.moveToProject).not.toHaveBeenCalled();
    expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
  });

  it('installs the NDR Alert Operations Suite before starting alert operations setup', async () => {
    const user = userEvent.setup();
    hubAPI.catalog.mockResolvedValueOnce({
      data: [{
        id: 'soc-workspace',
        type: 'component',
        name: 'NDR Alert Operations Suite',
        nameCn: 'NDR告警运营套件',
        state: 'available',
      }],
    });
    hubAPI.installStream.mockImplementationOnce(async (_type, _id, onProgress) => {
      onProgress({
        event: 'start',
        id: 'soc-workspace',
        type: 'component',
        name: 'NDR Alert Operations Suite',
        nameCn: 'NDR告警运营套件',
        total: 1,
        items: [{
          type: 'webui',
          id: 'soc_ui',
          name: 'SOC Workspace WebUI',
          status: 'pending',
        }],
      });
      onProgress({
        event: 'item',
        id: 'soc-workspace',
        type: 'component',
        name: 'NDR Alert Operations Suite',
        nameCn: 'NDR告警运营套件',
        total: 1,
        item: {
          type: 'webui',
          id: 'soc_ui',
          name: 'SOC Workspace WebUI',
          status: 'installed',
        },
      });
      onProgress({
        event: 'complete',
        id: 'soc-workspace',
        type: 'component',
        name: 'NDR Alert Operations Suite',
        nameCn: 'NDR告警运营套件',
        total: 1,
      });
    });

    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'welcome.alertOperations' }));

    await waitFor(() => {
      expect(hubAPI.installStream).toHaveBeenCalledWith('component', 'soc-workspace', expect.any(Function));
    });
    expect(await screen.findByText('场景套件安装进度')).toBeInTheDocument();
    expect(screen.getByText('SOC Workspace WebUI')).toBeInTheDocument();
    expect(screen.getByText('已安装')).toBeInTheDocument();
    expect(global.confirm).toHaveBeenCalledWith('welcome.socComponentInstallConfirm');
    expect(toast.success).not.toHaveBeenCalled();
    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({
          displayText: '@@flocks-instruction:welcome.alertOperations',
          parts: expect.arrayContaining([
            expect.objectContaining({
              text: 'welcome.alertOperationsSuggestion',
              type: 'text',
            }),
          ]),
        }),
      );
    });
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('');
  });

  it('shows a localized error when the NDR Alert Operations Suite is missing', async () => {
    const user = userEvent.setup();
    hubAPI.catalog.mockResolvedValueOnce({ data: [] });

    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'welcome.alertOperations' }));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(
        'welcome.socComponentMissingTitle',
        'welcome.socComponentMissingDescription',
      );
    });
    expect(hubAPI.install).not.toHaveBeenCalled();
    expect(hubAPI.installStream).not.toHaveBeenCalled();
    expect(client.post).not.toHaveBeenCalled();
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('');
  });

  it('shows a localized error title when NDR Alert Operations Suite installation fails', async () => {
    const user = userEvent.setup();
    hubAPI.catalog.mockResolvedValueOnce({
      data: [{
        id: 'soc-workspace',
        type: 'component',
        name: 'NDR Alert Operations Suite',
        nameCn: 'NDR告警运营套件',
        state: 'available',
      }],
    });
    hubAPI.installStream.mockRejectedValueOnce(new Error('install failed'));

    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'welcome.alertOperations' }));

    await waitFor(() => {
      expect(toast.error).toHaveBeenCalledWith(
        'welcome.socComponentInstallFailedTitle',
        'install failed',
      );
    });
    expect(await screen.findByText('场景套件安装进度')).toBeInTheDocument();
    expect(screen.getByText('安装失败: NDR告警运营套件')).toBeInTheDocument();
    expect(client.post).not.toHaveBeenCalled();
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('');
  });

  it('does not start alert operations setup when component installation is declined', async () => {
    const user = userEvent.setup();
    vi.mocked(global.confirm).mockReturnValueOnce(false);
    hubAPI.catalog.mockResolvedValueOnce({
      data: [{ id: 'soc-workspace', type: 'component', state: 'available' }],
    });

    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'welcome.alertOperations' }));

    await waitFor(() => {
      expect(hubAPI.catalog).toHaveBeenCalledWith({ type: 'component', q: 'soc-workspace' });
    });
    expect(hubAPI.install).not.toHaveBeenCalled();
    expect(hubAPI.installStream).not.toHaveBeenCalled();
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('');
  });

  it('does not auto-attach the previously selected session on first app visit', () => {
    localStorage.setItem('flocks:last-selected-session', 'session-1');

    renderSessionPage();

    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
  });

  it('attaches the previously selected session after the session page has been visited', () => {
    localStorage.setItem('flocks:last-selected-session', 'session-1');
    sessionStorage.setItem('flocks:sessions:visited', 'true');

    renderSessionPage();

    expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
  });

  it('does not auto-attach the previously selected session when entering from home', () => {
    localStorage.setItem('flocks:last-selected-session', 'session-1');
    sessionStorage.setItem('flocks:sessions:visited', 'true');

    renderSessionPage({
      pathname: '/sessions',
      state: { skipLastSelectedSessionRestore: true },
    });

    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
  });

  it('keeps session process groups collapsed by default and open while running', () => {
    renderSessionPage();

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-collapse-intermediate', 'true');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-process-groups-default-open', 'false');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-process-groups-open-while-active', 'true');
  });

  it('syncs selected session when query param changes after mount', async () => {
    const user = userEvent.setup();

    useSessions.mockReturnValue({
      sessions: [session, secondSession],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });

    function NavigateButton() {
      const navigate = useNavigate();
      return (
        <button type="button" onClick={() => navigate('/sessions?session=session-2')}>
          go-session-2
        </button>
      );
    }

    render(
      <MemoryRouter initialEntries={['/sessions']}>
        <NavigateButton />
        <SessionRoutes />
      </MemoryRouter>,
    );

    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');

    await user.click(screen.getByRole('button', { name: 'go-session-2' }));

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-2');
    });
  });

  it('keeps a selected session that is valid but missing from the current list', async () => {
    const request = deferred<typeof session & { canWrite: boolean }>();
    useSessions.mockReturnValue({
      sessions: [],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    sessionApi.get.mockReturnValue(request.promise);
    const fetchedSession = {
      ...session,
      id: 'session-missing-from-list',
      title: 'Fetched Session',
      canWrite: false,
    };

    renderSessionPage('/sessions?session=session-missing-from-list');

    await waitFor(() => {
      expect(sessionApi.get).toHaveBeenCalledWith('session-missing-from-list');
    });
    expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
    expect(screen.getByTestId('session-chat-skeleton')).not.toHaveClass('animate-pulse');
    expect(screen.getByTestId('workbench-refresh-status')).toHaveTextContent('restoringTask');

    await act(async () => {
      request.resolve(fetchedSession);
      await request.promise;
    });

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-missing-from-list');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-hide-input', 'true');
    });
  });

  it('keeps the target URL and shows an error when the session no longer exists', async () => {
    useSessions.mockReturnValue({
      sessions: [],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    sessionApi.get.mockRejectedValue({ response: { status: 404 } });

    renderSessionPage('/sessions?session=session-deleted');

    await waitFor(() => {
      expect(sessionApi.get).toHaveBeenCalledWith('session-deleted');
      expect(screen.getByRole('alert')).toHaveTextContent('sessionAccess.unavailable');
      expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
      expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-deleted');
    });
  });

  it('drops a URL initial message when the target session no longer exists', async () => {
    const user = userEvent.setup();
    const message = 'Do not send this to another session';
    sessionApi.get.mockRejectedValue({ response: { status: 404 } });

    renderSessionPage(`/sessions?session=session-deleted&message=${encodeURIComponent(message)}`);

    await waitFor(() => {
      expect(sessionApi.get).toHaveBeenCalledWith('session-deleted');
      expect(screen.getByRole('alert')).toHaveTextContent('sessionAccess.unavailable');
      expect(screen.queryByTestId('session-chat')).not.toBeInTheDocument();
      expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-deleted');
    });

    await user.click(screen.getByText('return-to-first'));

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-initial-message', '');
    });
  });

  it('lists the same visible agents as the Agent page selector logic', async () => {
    const user = userEvent.setup();
    useAgents.mockReturnValue({
      agents: [
        {
          name: 'rex',
          description: 'Rex',
          mode: 'primary',
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'explore',
          description: 'Explore',
          mode: 'subagent',
          native: true,
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'hidden-system',
          description: 'System',
          mode: 'subagent',
          tags: ['system'],
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'oracle',
          description: 'Oracle',
          mode: 'subagent',
          native: true,
          delegatable: false,
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
      ],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });

    renderSessionPage();

    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-mention-agents', 'rex,explore');

    await user.click(screen.getByRole('button', { name: 'chat.addMenu.agent' }));

    expect(screen.getByRole('button', { name: /Explore/i })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /hidden-system/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Oracle/i })).not.toBeInTheDocument();
  });

  it('opens a blank new-session draft without creating and resets the agent to Rex', async () => {
    const user = userEvent.setup();
    useAgents.mockReturnValue({
      agents: [
        {
          name: 'rex',
          description: 'Rex',
          mode: 'primary',
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'explore',
          description: 'Explore',
          mode: 'subagent',
          native: true,
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
      ],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    });
    await user.click(screen.getByRole('button', { name: 'chat.addMenu.agent' }));
    await user.click(screen.getByRole('button', { name: /Explore/i }));
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('subagent:explore');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-agent-name', 'rex');

    await user.click(screen.getByText('start-new-session'));

    expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
    expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
    expect(screen.getByRole('button', { name: 'projectPicker.title' })).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('menu', { name: 'projectPicker.title' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'chat.addMenu.agent' })).toBeInTheDocument();
  });

  it('shows the pinned model for the selected session on load', async () => {
    useSessions.mockReturnValue({
      sessions: [{
        ...session,
        provider: 'minimax',
        model: 'minimax-m3',
        model_pinned: true,
      }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: [],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', 'minimax/minimax-m3');
    });
    expect(defaultModelAPI.getResolved).toHaveBeenCalledTimes(1);
  });

  it('persists model changes to the selected session', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [session],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: [],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });
    sessionApi.update.mockResolvedValue({
      ...session,
      provider: 'minimax',
      model: 'minimax-m3',
      model_pinned: true,
    });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', 'openai/gpt-4o');
    });

    await user.click(screen.getByRole('button', { name: /GPT-4o/i }));
    await user.click(screen.getByRole('button', { name: /MiniMax M3/i }));

    await waitFor(() => {
      expect(sessionApi.update).toHaveBeenCalledWith('session-1', {
        provider: 'minimax',
        model: 'minimax-m3',
        model_pinned: true,
        model_auto: false,
      });
    });
    expect(refetchSessions).toHaveBeenCalled();
  });

  it('switches a pinned session to Auto without sending a synthetic model', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{
        ...session,
        provider: 'minimax',
        model: 'minimax-m3',
        model_pinned: true,
      }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', 'minimax/minimax-m3');
    });
    await user.click(screen.getByRole('button', { name: /MiniMax M3/i }));
    const autoButton = await screen.findByRole('button', { name: 'modelPicker.auto' });
    await user.click(autoButton);

    await waitFor(() => {
      expect(sessionApi.update).toHaveBeenCalledWith('session-1', {
        model_auto: true,
        model_pinned: false,
      });
    });
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', '');
  });

  it('does not offer Auto for a non-WebUI task session', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{ ...session, category: 'task' }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    const autoButton = await screen.findByRole('button', { name: 'modelPicker.auto' });
    expect(autoButton).toBeDisabled();
    expect(sessionApi.update).not.toHaveBeenCalled();
  });

  it('offers Auto for an entity configuration WebUI session', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{ ...session, category: 'entity-config' }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    const autoButton = await screen.findByRole('button', { name: 'modelPicker.auto' });
    expect(autoButton).toBeEnabled();
    await user.click(autoButton);
    expect(sessionApi.update).toHaveBeenCalledWith('session-1', {
      model_auto: true,
      model_pinned: false,
    });
  });

  it('does not offer Auto without a valid primary model', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [session],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: '', model_id: '' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    const autoButton = await screen.findByRole('button', { name: 'modelPicker.auto' });
    expect(autoButton).toBeDisabled();
    expect(sessionApi.update).not.toHaveBeenCalled();
  });

  it('keeps Auto available for a historical user session without a category field', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{ ...session, category: undefined }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    expect(await screen.findByRole('button', { name: 'modelPicker.auto' })).toBeEnabled();
  });

  it('uses primary model capabilities while Auto is selected', async () => {
    useSessions.mockReturnValue({
      sessions: [{ ...session, model_auto: true, model_pinned: false }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({
      data: {
        models: modelDefinitions.map((definition) => definition.id === 'gpt-4o'
          ? {
              ...definition,
              capabilities: { supports_vision: true },
              limits: { context_window: 200000 },
            }
          : {
              ...definition,
              capabilities: { supports_vision: false },
              limits: { context_window: 32000 },
            }),
      },
    });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-supports-vision', 'true');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-context-window', '200000');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', '');
    });
  });

  it('turns Auto off when a concrete model is selected', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{ ...session, model_auto: true, model_pinned: false }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await user.click(await screen.findByRole('button', { name: /^modelPicker\.auto/i }));
    await user.click(screen.getByRole('button', { name: /MiniMax M3/i }));

    await waitFor(() => {
      expect(sessionApi.update).toHaveBeenCalledWith('session-1', {
        provider: 'minimax',
        model: 'minimax-m3',
        model_pinned: true,
        model_auto: false,
      });
    });
  });

  it('keeps an existing Auto session selected with a valid primary model', async () => {
    useSessions.mockReturnValue({
      sessions: [{ ...session, model_auto: true, model_pinned: false }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByRole('button', { name: /^modelPicker\.auto/i })).toBeInTheDocument();
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', '');
    });
  });

  describe('reasoning effort', () => {
    const gptEffort = {
      levels: ['low', 'medium', 'high', 'xhigh'],
      configured: null,
      default: 'high',
      effective: 'high',
      applies_when_off: false,
      pinned_by_extra_body: false,
      extra_body_effort: null,
      reasoning_off: false,
    };

    beforeEach(() => {
      useProviders.mockReturnValue({
        providers: modelProviders,
        connectedIds: ['openai', 'minimax'],
        loading: false,
        error: null,
        refetch: vi.fn(),
      });
      defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
      modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });
      modelSettingsAPI.get.mockImplementation(async (providerId: string) => ({
        data: { reasoning_effort_options: providerId === 'openai' ? gptEffort : null },
      }));
    });

    it('shows the model\'s level and sends the level the session picks', async () => {
      const user = userEvent.setup();
      renderSessionPage('/sessions?session=session-1');

      const chip = await screen.findByRole('button', { name: 'reasoningPicker.chipTitleFollow' });
      expect(modelSettingsAPI.get).toHaveBeenCalledWith('openai', 'gpt-4o', { reasoning: true });
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', '');

      await user.click(chip);
      await user.click(screen.getByRole('menuitemradio', { name: /reasoningPicker.levels.low/ }));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', 'low');
      expect(localStorage.getItem('flocks:session-reasoning-effort:session-1')).toBe('low');

      await user.click(screen.getByRole('button', { name: 'reasoningPicker.chipTitle' }));
      await user.click(screen.getByRole('menuitemradio', { name: /reasoningPicker.follow/ }));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', '');
      expect(localStorage.getItem('flocks:session-reasoning-effort:session-1')).toBeNull();
    });

    it('keeps a session\'s level for the models that offer it', async () => {
      const user = userEvent.setup();
      localStorage.setItem('flocks:session-reasoning-effort:session-1', 'xhigh');
      renderSessionPage('/sessions?session=session-1');

      await screen.findByRole('button', { name: 'reasoningPicker.chipTitle' });
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', 'xhigh');

      // MiniMax M3 takes no level: nothing is sent and no picker is shown, but the choice stays.
      await user.click(screen.getByRole('button', { name: /GPT-4o/i }));
      await user.click(screen.getByRole('button', { name: /MiniMax M3/i }));
      await waitFor(() => {
        expect(screen.queryByRole('button', { name: /reasoningPicker/ })).not.toBeInTheDocument();
      });
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', '');
      expect(localStorage.getItem('flocks:session-reasoning-effort:session-1')).toBe('xhigh');
    });

    it('sends the draft\'s level with a new chat and keeps it for the session that chat creates', async () => {
      const user = userEvent.setup();
      useSessions.mockReturnValue({
        sessions: [],
        loading: false,
        error: null,
        refetch: refetchSessions,
        updateSessionTitle,
        removeSession,
        removeSessions,
        addSession,
      });
      renderSessionPage();

      await user.click(await screen.findByRole('button', { name: 'reasoningPicker.chipTitleFollow' }));
      await user.click(screen.getByRole('menuitemradio', { name: /reasoningPicker.levels.medium/ }));
      expect(localStorage.getItem('flocks:session-reasoning-effort:draft')).toBe('medium');
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

      await waitFor(() => {
        expect(client.post).toHaveBeenCalledWith(
          '/api/session/session-2/prompt_async',
          expect.objectContaining({ variant: 'medium' }),
        );
      });
      await waitFor(() => {
        expect(localStorage.getItem('flocks:session-reasoning-effort:session-2')).toBe('medium');
      });
      expect(localStorage.getItem('flocks:session-reasoning-effort:draft')).toBeNull();
    });

    it('reads the model\'s levels again when the session tab comes back on screen', async () => {
      const user = userEvent.setup();
      modelSettingsAPI.get.mockImplementation(async (providerId: string) => ({
        data: { reasoning_effort_options: providerId === 'openai' ? { ...gptEffort, reasoning_off: true } : null },
      }));
      renderSessionPageInKeepAliveTabs('/sessions?session=session-1');
      expect(await screen.findByRole('button', { name: 'reasoningPicker.offTitle' })).toHaveAttribute('aria-disabled', 'true');
      expect(modelSettingsAPI.get).toHaveBeenCalledTimes(1);

      await user.click(screen.getByText('leave-session-page'));
      expect(sessionsPaneState()).toBe('inactive');
      // Reasoning is switched back on in the model list meanwhile.
      modelSettingsAPI.get.mockImplementation(async (providerId: string) => ({
        data: { reasoning_effort_options: providerId === 'openai' ? gptEffort : null },
      }));
      await user.click(screen.getByText('history-back'));
      expect(sessionsPaneState()).toBe('active');

      const chip = await screen.findByRole('button', { name: 'reasoningPicker.chipTitleFollow' });
      expect(chip).not.toHaveAttribute('aria-disabled');
      expect(modelSettingsAPI.get).toHaveBeenCalledTimes(2);
    });

    it('keeps the draft\'s level for the new session when the user leaves before the first reply', async () => {
      const request = deferred<{ data: Record<string, never> }>();
      client.post.mockImplementation((url: string) => url === '/api/session/session-2/prompt_async'
        ? request.promise
        : url === '/api/session' ? Promise.resolve({ data: secondSession }) : Promise.resolve({ data: {} }));
      const user = userEvent.setup();
      useSessions.mockReturnValue({
        sessions: [],
        loading: false,
        error: null,
        refetch: refetchSessions,
        updateSessionTitle,
        removeSession,
        removeSessions,
        addSession,
      });
      renderSessionPage();

      await user.click(await screen.findByRole('button', { name: 'reasoningPicker.chipTitleFollow' }));
      await user.click(screen.getByRole('menuitemradio', { name: /reasoningPicker.levels.medium/ }));
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      await waitFor(() => expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async', expect.objectContaining({ variant: 'medium' }),
      ));
      await user.click(screen.getByText('leave-session-page'));
      await act(async () => { request.resolve({ data: {} }); await request.promise; });

      await waitFor(() => expect(addSession).toHaveBeenCalled());
      expect(localStorage.getItem('flocks:session-reasoning-effort:session-2')).toBe('medium');
    });

    it('sends no level with a new chat that follows the model', async () => {
      const user = userEvent.setup();
      useSessions.mockReturnValue({
        sessions: [],
        loading: false,
        error: null,
        refetch: refetchSessions,
        updateSessionTitle,
        removeSession,
        removeSessions,
        addSession,
      });
      renderSessionPage();

      await screen.findByRole('button', { name: 'reasoningPicker.chipTitleFollow' });
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      await waitFor(() => {
        expect(client.post).toHaveBeenCalledWith(
          '/api/session/session-2/prompt_async',
          expect.not.objectContaining({ variant: expect.anything() }),
        );
      });
    });

    it('waits for the model\'s levels before a new chat sent right after loading carries the draft\'s level', async () => {
      const levels = deferred<{ data: { reasoning_effort_options: typeof gptEffort | null } }>();
      modelSettingsAPI.get.mockImplementation((providerId: string) => providerId === 'openai'
        ? levels.promise
        : Promise.resolve({ data: { reasoning_effort_options: null } }));
      localStorage.setItem('flocks:session-reasoning-effort:draft', 'high');
      const user = userEvent.setup();
      useSessions.mockReturnValue({
        sessions: [],
        loading: false,
        error: null,
        refetch: refetchSessions,
        updateSessionTitle,
        removeSession,
        removeSessions,
        addSession,
      });
      renderSessionPage();

      await waitFor(() => expect(modelSettingsAPI.get).toHaveBeenCalledWith('openai', 'gpt-4o', { reasoning: true }));
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      await waitFor(() => expect(client.post).toHaveBeenCalledWith('/api/session', expect.anything()));
      expect(client.post).not.toHaveBeenCalledWith('/api/session/session-2/prompt_async', expect.anything());

      await act(async () => { levels.resolve({ data: { reasoning_effort_options: gptEffort } }); await levels.promise; });
      await waitFor(() => expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({ variant: 'high' }),
      ));
    });

    it('reads the levels of the model a new chat was sent with, even if the model changes while the chat is created', async () => {
      const created = deferred<{ data: typeof secondSession }>();
      client.post.mockImplementation((url: string) => url === '/api/session'
        ? created.promise
        : Promise.resolve({ data: {} }));
      localStorage.setItem('flocks:session-reasoning-effort:draft', 'high');
      const user = userEvent.setup();
      useSessions.mockReturnValue({
        sessions: [],
        loading: false,
        error: null,
        refetch: refetchSessions,
        updateSessionTitle,
        removeSession,
        removeSessions,
        addSession,
      });
      renderSessionPage();

      await screen.findByRole('button', { name: 'reasoningPicker.chipTitle' });
      await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));
      // MiniMax M3 takes no level; the chat was sent with GPT-4o, which offers 高.
      await user.click(screen.getByRole('button', { name: /GPT-4o/i }));
      await user.click(screen.getByRole('button', { name: /MiniMax M3/i }));
      await waitFor(() => {
        expect(screen.queryByRole('button', { name: /reasoningPicker/ })).not.toBeInTheDocument();
      });
      await act(async () => { created.resolve({ data: secondSession }); await created.promise; });

      await waitFor(() => expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.objectContaining({ variant: 'high' }),
      ));
      await waitFor(() => {
        expect(localStorage.getItem('flocks:session-reasoning-effort:session-2')).toBe('high');
      });
    });

    it('waits for the model\'s levels before a prompt in a just-opened session carries its level', async () => {
      const levels = deferred<{ data: { reasoning_effort_options: typeof gptEffort | null } }>();
      modelSettingsAPI.get.mockImplementation((providerId: string) => providerId === 'openai'
        ? levels.promise
        : Promise.resolve({ data: { reasoning_effort_options: null } }));
      localStorage.setItem('flocks:session-reasoning-effort:session-1', 'high');
      const user = userEvent.setup();
      renderSessionPage('/sessions?session=session-1');

      await waitFor(() => expect(modelSettingsAPI.get).toHaveBeenCalledWith('openai', 'gpt-4o', { reasoning: true }));
      // Nothing is sent yet while the levels load (the old behaviour sent no level here).
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', '');
      await user.click(screen.getByRole('button', { name: 'mock-resolve-reasoning-effort' }));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-resolved-reasoning-effort', '');

      await act(async () => { levels.resolve({ data: { reasoning_effort_options: gptEffort } }); await levels.promise; });
      await waitFor(() => {
        expect(screen.getByTestId('session-chat')).toHaveAttribute('data-resolved-reasoning-effort', 'high');
      });
      expect(screen.getByRole('button', { name: 'reasoningPicker.chipTitle' })).toBeInTheDocument();
    });

    it('says so and follows the model when the levels cannot be read, and reads them again on click', async () => {
      modelSettingsAPI.get.mockImplementation(async (providerId: string) => {
        if (providerId === 'openai') throw new Error('offline');
        return { data: { reasoning_effort_options: null } };
      });
      localStorage.setItem('flocks:session-reasoning-effort:session-1', 'high');
      const user = userEvent.setup();
      renderSessionPage('/sessions?session=session-1');

      const failed = await screen.findByRole('button', { name: 'reasoningPicker.failedTitle' });
      await user.click(screen.getByRole('button', { name: 'mock-resolve-reasoning-effort' }));
      await waitFor(() => {
        expect(screen.getByTestId('session-chat')).toHaveAttribute('data-resolved-reasoning-effort', 'none');
      });
      expect(toast.warning).toHaveBeenCalledWith('reasoningPicker.failedSend');
      expect(localStorage.getItem('flocks:session-reasoning-effort:session-1')).toBe('high');

      const calls = modelSettingsAPI.get.mock.calls.length;
      modelSettingsAPI.get.mockImplementation(async (providerId: string) => ({
        data: { reasoning_effort_options: providerId === 'openai' ? gptEffort : null },
      }));
      await user.click(failed);
      expect(await screen.findByRole('button', { name: 'reasoningPicker.chipTitle' })).toBeInTheDocument();
      expect(modelSettingsAPI.get.mock.calls.length).toBeGreaterThan(calls);
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-reasoning-effort', 'high');
    });
  });

  it('creates a blank-session Auto chat without a model override', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage();

    await user.click(await screen.findByRole('button', { name: /GPT-4o/i }));
    await user.click(await screen.findByRole('button', { name: 'modelPicker.auto' }));
    await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith('/api/session', {
        title: 'New Session',
        model_auto: true,
      });
      expect(client.post).toHaveBeenCalledWith(
        '/api/session/session-2/prompt_async',
        expect.not.objectContaining({ model: expect.anything() }),
      );
    });
  });

  it('resets the selected model to the default when starting a new session', async () => {
    const user = userEvent.setup();
    useSessions.mockReturnValue({
      sessions: [{
        ...session,
        provider: 'minimax',
        model: 'minimax-m3',
        model_pinned: true,
      }],
      loading: false,
      error: null,
      refetch: refetchSessions,
      updateSessionTitle,
      removeSession,
      removeSessions,
      addSession,
    });
    useProviders.mockReturnValue({
      providers: modelProviders,
      connectedIds: [],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });
    defaultModelAPI.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    modelV2API.listDefinitions.mockResolvedValue({ data: { models: modelDefinitions } });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', 'minimax/minimax-m3');
    });

    await user.click(screen.getByText('start-new-session'));

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-model', 'openai/gpt-4o');
    });
    expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
  });

  it('lets the user choose a project before the first message creates the session', async () => {
    const user = userEvent.setup();
    client.get.mockResolvedValue({
      data: [
        { id: 'default', worktree: '/tmp/project', name: '默认', isDefault: true },
        { id: 'prj_labs', worktree: '/tmp/labs', name: 'Labs', canWrite: true },
      ],
    });

    renderSessionPage('/sessions?session=session-1');

    await waitFor(() => {
      expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1');
    });
    await user.click(screen.getByText('start-new-session'));

    expect(client.post).not.toHaveBeenCalledWith('/api/session', expect.anything());
    await user.click(screen.getByRole('button', { name: 'projectPicker.title' }));
    await user.click(screen.getByRole('menuitemradio', { name: 'Labs' }));
    await user.click(screen.getByRole('button', { name: 'mock-create-and-send' }));

    await waitFor(() => {
      expect(client.post).toHaveBeenCalledWith('/api/session', {
        title: 'New Session',
        projectID: 'prj_labs',
      });
    });
  });

  it('creates a project from the composer picker in a page-level dialog and selects it', async () => {
    const user = userEvent.setup();
    client.get.mockImplementation((url: string) => Promise.resolve({
      data: url === '/api/project' ? [{ id: 'prj_labs', worktree: '/tmp/labs', name: 'Labs', canWrite: true }] : {},
    }));
    client.post.mockImplementation((url: string) => Promise.resolve({
      data: url === '/api/project' ? { id: 'prj_new', worktree: '/tmp/new-project', name: 'New project' } : {},
    }));
    const projectsChanged = vi.fn();
    window.addEventListener('flocks:projects-changed', projectsChanged);
    try {
      renderSessionPage();
      await user.click(screen.getByRole('button', { name: 'projectPicker.title' }));
      await user.click(screen.getByRole('menuitem', { name: 'projectPicker.create' }));

      const dialog = await screen.findByRole('dialog', { name: 'history.newFolder' });
      // Rendered on <body>, not inside the page layout.
      expect(dialog.closest('[data-testid="session-chat"]')).toBeNull();
      await user.type(within(dialog).getByLabelText('history.projectName'), 'New project');
      await user.clear(within(dialog).getByLabelText('history.folderPath'));
      await user.type(within(dialog).getByLabelText('history.folderPath'), '/tmp/new-project');
      await user.click(within(dialog).getByRole('button', { name: 'history.createFolder' }));

      await waitFor(() => expect(screen.queryByRole('dialog', { name: 'history.newFolder' })).not.toBeInTheDocument());
      expect(client.post).toHaveBeenCalledWith('/api/project', expect.objectContaining({ worktree: '/tmp/new-project' }));
      expect(projectsChanged).toHaveBeenCalled();
      expect(screen.getByRole('button', { name: 'projectPicker.title' })).toHaveTextContent('New project');
    } finally {
      window.removeEventListener('flocks:projects-changed', projectsChanged);
    }
  });

  it('keeps a newly created project selected while the project list refresh is still pending', async () => {
    const user = userEvent.setup();
    let created = false;
    let releaseList: (() => void) | undefined;
    client.get.mockImplementation((url: string) => {
      if (url !== '/api/project') return Promise.resolve({ data: {} });
      const data = [{ id: 'prj_labs', worktree: '/tmp/labs', name: 'Labs', canWrite: true }];
      // After the project is created the list request hangs, then returns without it.
      return created ? new Promise((resolve) => { releaseList = () => resolve({ data }); }) : Promise.resolve({ data });
    });
    client.post.mockImplementation((url: string) => {
      if (url === '/api/project') created = true;
      return Promise.resolve({ data: url === '/api/project' ? { id: 'prj_new', worktree: '/tmp/new-project', name: 'New project' } : {} });
    });
    renderSessionPage();
    await user.click(screen.getByRole('button', { name: 'projectPicker.title' }));
    await user.click(screen.getByRole('menuitem', { name: 'projectPicker.create' }));
    const dialog = await screen.findByRole('dialog', { name: 'history.newFolder' });
    await user.type(within(dialog).getByLabelText('history.projectName'), 'New project');
    await user.clear(within(dialog).getByLabelText('history.folderPath'));
    await user.type(within(dialog).getByLabelText('history.folderPath'), '/tmp/new-project');
    await user.click(within(dialog).getByRole('button', { name: 'history.createFolder' }));

    await waitFor(() => expect(screen.getByRole('button', { name: 'projectPicker.title' })).toHaveTextContent('New project'));
    await waitFor(() => expect(releaseList).toBeDefined());
    await act(async () => { releaseList?.(); });
    expect(screen.getByRole('button', { name: 'projectPicker.title' })).toHaveTextContent('New project');
  });

  it('keeps Rex as the default while selecting a one-turn subagent reference', async () => {
    const user = userEvent.setup();
    useAgents.mockReturnValue({
      agents: [
        {
          name: 'rex',
          description: 'Rex',
          mode: 'primary',
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'explore',
          description: 'Explore',
          mode: 'subagent',
          native: true,
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
      ],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });

    renderSessionPage();

    await user.click(screen.getByRole('button', { name: 'chat.addMenu.agent' }));
    expect(screen.queryByRole('button', { name: /Rex/i })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /Explore/i }));
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('subagent:explore');
    expect(screen.getByTestId('session-chat')).toHaveAttribute('data-agent-name', 'rex');
  });

  it('inserts the selected agent as a structured subagent reference', async () => {
    const user = userEvent.setup();
    useAgents.mockReturnValue({
      agents: [
        {
          name: 'rex',
          description: 'Rex',
          mode: 'primary',
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
        {
          name: 'explore',
          description: 'Explore',
          mode: 'subagent',
          native: true,
          permission: [],
          options: {},
          skills: [],
          tools: [],
        },
      ],
      loading: false,
      error: null,
      refetch: vi.fn(),
    });

    renderSessionPage();

    await user.click(screen.getByRole('button', { name: 'chat.addMenu.agent' }));
    await user.click(screen.getByRole('button', { name: /Explore/i }));

    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('subagent:explore');
  });

  it('inserts selected workflows and skills as composer references', async () => {
    const user = userEvent.setup();
    workflowAPI.listSummaries.mockResolvedValue({
      data: [{
        id: 'alert-triage',
        name: 'Alert triage',
        description: 'Investigate security alerts',
        category: 'security',
        status: 'active',
        source: 'project',
        createdAt: 1,
        updatedAt: 1,
        nodeCount: 2,
        stats: {
          callCount: 0,
          successCount: 0,
          errorCount: 0,
          totalRuntime: 0,
          avgRuntime: 0,
          thumbsUp: 0,
          thumbsDown: 0,
        },
      }],
    });
    skillAPI.status.mockResolvedValue({
      data: [{
        name: 'diagnose',
        description: 'Debug difficult failures',
        location: '/skills/diagnose',
        source: 'project',
        eligible: true,
      }],
    });

    renderSessionPage();

    await user.click(screen.getByRole('button', { name: 'mock-open-add-menu' }));
    const skillButton = screen.getByRole('button', { name: 'chat.addMenu.skills' });
    const workflowButton = screen.getByRole('button', { name: 'chat.addMenu.workflows' });
    const menuButtons = screen.getAllByRole('button');
    expect(menuButtons.indexOf(skillButton)).toBeLessThan(menuButtons.indexOf(workflowButton));
    for (const button of [skillButton, workflowButton]) {
      const iconContainer = button.querySelector('svg')?.parentElement;
      expect(iconContainer).not.toHaveClass('rounded-lg', 'border', 'bg-white');
      expect(iconContainer?.className).not.toContain('shadow-');
    }

    await user.click(workflowButton);
    expect(screen.queryByText('security')).not.toBeInTheDocument();
    await user.click(await screen.findByRole('button', { name: /Alert triage/i }));
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('workflow:alert-triage');

    await user.click(screen.getByRole('button', { name: 'mock-open-add-menu' }));
    await user.click(screen.getByRole('button', { name: 'chat.addMenu.skills' }));
    await user.click(await screen.findByRole('button', { name: /diagnose/i }));
    expect(screen.getByTestId('mock-chat-input')).toHaveTextContent('skill:diagnose');
    expect(screen.getByText('chat.addMenu.selectSkill')).toBeInTheDocument();
  });

  describe('live connection indicator', () => {
    it('shows reconnecting, then connection failed with a retry, and hides when connected', async () => {
      const user = userEvent.setup();
      renderSessionPage('/sessions?session=session-1');
      await screen.findByRole('button', { name: 'mock-sse-failed' });

      expect(screen.queryByTestId('sse-status')).toBeNull();
      await user.click(screen.getByRole('button', { name: 'mock-sse-reconnecting' }));
      expect(screen.getByTestId('sse-status')).toHaveAttribute('data-sse-status', 'reconnecting');
      expect(screen.getByTestId('sse-status')).toHaveTextContent('reconnecting');

      await user.click(screen.getByRole('button', { name: 'mock-sse-failed' }));
      const failed = screen.getByTestId('sse-status');
      expect(failed).toHaveAttribute('data-sse-status', 'failed');
      expect(failed).toHaveTextContent('connectionFailed');
      expect(within(failed).getByRole('button', { name: 'chat.retry' })).toBeInTheDocument();

      await user.click(screen.getByRole('button', { name: 'mock-sse-connected' }));
      expect(screen.queryByTestId('sse-status')).toBeNull();
    });
  });

  describe('REA shortcut', () => {
    type ReaState =
      | 'not_installed' | 'installing' | 'validating' | 'ready'
      | 'install_failed' | 'degraded' | 'uninstalling' | 'uninstall_failed';
    const reaStatus = (overrides: Record<string, unknown> = {}) => ({
      package: 'rea-agents',
      version: '6.4.0',
      state: 'not_installed' as ReaState,
      installed: false,
      tier: null,
      canInstall: true,
      badge: true,
      firstInstallCompleted: false,
      installSessionId: null,
      removable: false,
      degradedProblems: [],
      verification: null,
      environment: { ok: true, nodeRequirement: '^22.19.0', checks: [] },
      job: null,
      uninstallJob: null,
      ...overrides,
    });

    function mockRea(overrides: Record<string, unknown> = {}) {
      const current = { value: reaStatus(overrides) };
      const fallbackGet = client.get.getMockImplementation();
      client.get.mockImplementation((url: string, ...rest: unknown[]) => (
        url === '/api/rea/status'
          ? Promise.resolve({ data: current.value })
          : fallbackGet ? fallbackGet(url, ...rest) : Promise.resolve({ data: [] })
      ));
      return current;
    }

    const composerText = () => screen.getByTestId('mock-chat-input').textContent;
    // PRD v0.7: clicking the entry adds no message, conversation or install.
    const expectNothingSent = () => {
      expect(client.post.mock.calls.filter(([url]) => (
        url === '/api/session' || String(url).includes('/prompt_async') || String(url).startsWith('/api/rea/')
      ))).toEqual([]);
    };

    beforeEach(() => {
      __resetReaStateForTesting();
      window.localStorage.clear();
      welcomeProbe.forSessions = false;
    });

    it('sits in the shortcut row with the plug icon and the 「新」 badge', async () => {
      mockRea();
      renderSessionPage();
      const shortcut = await screen.findByTestId('rea-shortcut');
      const row = screen.getByTestId('welcome-shortcuts');
      expect(row).toContainElement(shortcut);
      expect(within(row).getByText('welcome.alertOperations')).toBeInTheDocument();
      expect(shortcut).toHaveTextContent('rea.entry.label');
      await waitFor(() => expect(within(shortcut).getByTestId('rea-new-badge')).toHaveTextContent('rea.entry.badge'));
    });

    it('drops the badge when the status says so', async () => {
      mockRea({ badge: false });
      renderSessionPage();
      const shortcut = await screen.findByTestId('rea-shortcut');
      await waitFor(() => expect(client.get).toHaveBeenCalledWith('/api/rea/status', expect.anything()));
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
      expect(within(shortcut).queryByTestId('rea-new-badge')).not.toBeInTheDocument();
    });

    it('fills the full install guide into the message box of the new conversation and sends nothing', async () => {
      const user = userEvent.setup();
      mockRea();
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      expectNothingSent();
      expect(screen.getByTestId('session-location')).toHaveTextContent(/^\/sessions$/);
      const chat = screen.getByTestId('session-chat');
      expect(chat).toHaveTextContent('no-session');
      // What the user sends goes to Rex in Build mode, the same as the guide was meant for.
      expect(chat).toHaveAttribute('data-agent-name', 'rex');
      expect(chat).toHaveAttribute('data-execution-mode', 'build');
    });

    it('switches a plan-mode draft to Build when it fills the guide in', async () => {
      const user = userEvent.setup();
      window.localStorage.setItem('flocks:session-execution-mode:draft', 'plan');
      mockRea();
      renderSessionPage();
      expect(await screen.findByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan');
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
    });

    it('fills the analysis prompt in once REA is ready, for members too', async () => {
      const user = userEvent.setup();
      mockRea({ state: 'ready', installed: true, badge: false, canInstall: false });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.usePrompt'));
      expectNothingSent();
    });

    it.each([
      ['install', 'not_installed', true, 'rea.installPrompt'],
      ['use', 'ready', true, 'rea.usePrompt'],
      ['install from a session missing in the list', 'not_installed', false, 'rea.installPrompt'],
      ['use when degraded', 'degraded', true, 'rea.usePrompt'],
    ])('prefills the current session without creating, sending or moving a session for REA %s', async (_label, state, listed, prompt) => {
      welcomeProbe.forSessions = true;
      const folderSession = { ...session, projectID: 'prj_demo', effectiveProjectID: 'prj_demo' };
      useSessions.mockReturnValue({
        ...useSessions(), sessions: listed ? [folderSession] : [],
      });
      sessionApi.get.mockResolvedValue(folderSession);
      mockRea({ state, installSessionId: 'session-old' });
      renderSessionPage('/sessions/session-1');
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1'));
      await userEvent.setup().click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe(prompt));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-agent-name', 'rex');
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
      expect(sendWelcomePrompt).not.toHaveBeenCalled();
      expectNothingSent();
      expect(client.patch).not.toHaveBeenCalled();
      expect(sessionApi.moveToProject).not.toHaveBeenCalled();
      expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
    });

    it.each(['installing', 'validating', 'install_failed'])('opens the existing install conversation when REA is %s elsewhere', async (state) => {
      welcomeProbe.forSessions = true;
      useSessions.mockReturnValue({
        ...useSessions(), sessions: [session, { ...secondSession, id: 'session-old' }],
      });
      mockRea({ state, installSessionId: 'session-old' });
      renderSessionPage('/sessions/session-1');
      await userEvent.setup().click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-old'));
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-old'));
      expect(composerText()).toBe(state === 'install_failed' ? 'rea.repairPrompt' : '');
      expect(sendWelcomePrompt).not.toHaveBeenCalled();
      expectNothingSent();
    });

    it('does not prefill or send a shortcut to a read-only session', async () => {
      welcomeProbe.forSessions = true;
      useSessions.mockReturnValue({ ...useSessions(), sessions: [{ ...session, canWrite: false }] });
      mockRea();
      renderSessionPage('/sessions/session-1');
      await userEvent.setup().click(await screen.findByTestId('rea-shortcut'));
      expect(composerText()).toBe('');
      expect(sendWelcomePrompt).not.toHaveBeenCalled();
      expect(client.post).not.toHaveBeenCalled();
    });

    it('fills the analysis prompt in when REA broke after passing (Rex repairs first)', async () => {
      const user = userEvent.setup();
      mockRea({ state: 'degraded', badge: false });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.usePrompt'));
      expectNothingSent();
    });

    it('fills the guide in again after a failed install without a recent install conversation', async () => {
      const user = userEvent.setup();
      mockRea({ state: 'install_failed' });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      expectNothingSent();
    });

    it('hands the install conversation over in Build mode even when it was left in Plan mode', async () => {
      const user = userEvent.setup();
      window.localStorage.setItem('flocks:session-execution-mode:session-1', 'plan');
      mockRea({ state: 'install_failed', installSessionId: 'session-1' });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1'));
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build'));
      expect(window.localStorage.getItem('flocks:session-execution-mode:session-1')).toBeNull();
      expectNothingSent();
    });

    it('fills the repair request in when the install conversation is the one on screen', async () => {
      const user = userEvent.setup();
      // e.g. the install conversation was cleared, so it shows the shortcut again, and left in Plan mode
      welcomeProbe.forSessions = true;
      window.localStorage.setItem('flocks:session-execution-mode:session-1', 'plan');
      mockRea({ state: 'install_failed', installSessionId: 'session-1' });
      renderSessionPage('/sessions/session-1');
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'plan'));
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.repairPrompt'));
      expect(screen.getByTestId('session-chat')).toHaveAttribute('data-execution-mode', 'build');
      expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
      expectNothingSent();
    });

    it('continues a failed install in its conversation, with the repair request in the message box', async () => {
      const user = userEvent.setup();
      mockRea({ state: 'install_failed', installSessionId: 'session-1' });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1'));
      expect(window.localStorage.getItem('flocks:chat-draft:session-1')).toBe('rea.repairPrompt');
      await waitFor(() => expect(composerText()).toBe('rea.repairPrompt'));
      expectNothingSent();
    });

    it('fills the guide into an empty conversation that already has an id, and only there', async () => {
      const user = userEvent.setup();
      welcomeProbe.forSessions = true;
      mockRea();
      renderSessionPage('/sessions/session-1');
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1'));
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1');
      expectNothingSent();
      await user.click(screen.getByText('start-new-session'));
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session'));
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
      expect(composerText()).toBe('');
    });

    it('does not carry the filled guide into another conversation', async () => {
      const user = userEvent.setup();
      mockRea();
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      await user.click(screen.getByText('return-to-first'));
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('session-1'));
      expect(composerText()).toBe('');
      await user.click(screen.getByText('start-new-session'));
      await waitFor(() => expect(screen.getByTestId('session-chat')).toHaveTextContent('no-session'));
      expect(composerText()).toBe('');
    });

    it.each([
      ['member, not installed', { canInstall: false }, 'info', 'rea.entry.memberInstall'],
      ['member, install failed', { canInstall: false, state: 'install_failed' }, 'info', 'rea.entry.memberRepair'],
      ['uninstalling', { state: 'uninstalling' }, 'info', 'rea.entry.uninstalling'],
      ['uninstall failed', { state: 'uninstall_failed', uninstallJob: { residues: ['x'] } }, 'warning', 'rea.entry.uninstallFailed'],
      ['installing elsewhere', { state: 'installing', job: { stage: 'components', progress: 10 } }, 'info', 'rea.entry.installing'],
    ])('fills nothing in when %s', async (_label, overrides, kind, message) => {
      const user = userEvent.setup();
      mockRea(overrides);
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect((toast as Record<string, ReturnType<typeof vi.fn>>)[kind]).toHaveBeenCalledWith(message));
      expect(composerText()).toBe('');
      expectNothingSent();
    });

    it('opens the running install conversation of this administrator', async () => {
      const user = userEvent.setup();
      mockRea({ state: 'validating', installSessionId: 'session-1', job: { stage: 'validate', progress: 65 } });
      renderSessionPage();
      await user.click(await screen.findByTestId('rea-shortcut'));
      await waitFor(() => expect(screen.getByTestId('session-location')).toHaveTextContent('/sessions/session-1'));
      expect(window.localStorage.getItem('flocks:chat-draft:session-1')).toBeNull();
      expectNothingSent();
    });

    it('runs the plugin square action once per navigation', async () => {
      mockRea();
      const view = renderSessionPage({
        pathname: '/sessions',
        state: { skipLastSelectedSessionRestore: true, reaEntry: 'install' },
      });
      await waitFor(() => expect(composerText()).toBe('rea.installPrompt'));
      expectNothingSent();
      view.unmount();
      // Remounting the same history entry (as after a reload) does not fill it in again.
      renderSessionPage({
        pathname: '/sessions',
        state: { skipLastSelectedSessionRestore: true, reaEntry: 'install' },
      });
      await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)); });
      expect(composerText()).toBe('');
    });

    it('fills the analysis prompt in for the plugin square 「使用」', async () => {
      mockRea({ state: 'ready', installed: true, badge: false });
      renderSessionPage({
        pathname: '/sessions',
        state: { skipLastSelectedSessionRestore: true, reaEntry: 'use' },
      });
      await waitFor(() => expect(composerText()).toBe('rea.usePrompt'));
      expectNothingSent();
    });

    it('fills the repair request in for a broken REA from the plugin square', async () => {
      mockRea({ state: 'degraded', badge: false });
      renderSessionPage({
        pathname: '/sessions',
        state: { skipLastSelectedSessionRestore: true, reaEntry: 'repair' },
      });
      await waitFor(() => expect(composerText()).toBe('rea.repairPrompt'));
      expectNothingSent();
    });
  });
});
