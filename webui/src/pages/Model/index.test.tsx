import React from 'react';
import { act, cleanup, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { vi } from 'vitest';

import ModelPage from './index';
import { backendError, renderWithRouter } from '@/test/helpers';

const mocks = vi.hoisted(() => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    warning: vi.fn(),
    info: vi.fn(),
  },
  useProviders: vi.fn(),
  refetch: vi.fn(),
  getSummary: vi.fn(),
  getResolved: vi.fn(),
  getFallbacks: vi.fn(),
  setFallbacks: vi.fn(),
  listDefinitions: vi.fn(),
  createDefinition: vi.fn(),
  getModelSettings: vi.fn(),
  listModelSettings: vi.fn(),
  updateModelSettings: vi.fn(),
  catalogList: vi.fn(),
  createProvider: vi.fn(),
  getCredentials: vi.fn(),
  revealCredentials: vi.fn(),
  setCredentials: vi.fn(),
  testCredentials: vi.fn(),
  discoverModels: vi.fn(),
  importModels: vi.fn(),
  getModelInventory: vi.fn(),
  saveModelInventory: vi.fn(),
  checkKey: vi.fn(),
  deleteDefault: vi.fn(),
  deleteDefinition: vi.fn(),
  sseOptions: null as null | { onReconnect?: () => void },
  authUser: { role: 'admin' } as { role: 'admin' | 'member' },
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, params?: Record<string, unknown>) => {
      if (key === 'status.models') return `${params?.count ?? 0} models`;
      if (key === 'configuration.modelCount') return `${params?.enabled}/${params?.total} enabled`;
      if (key === 'wizard.saveAndAddModels') return `Save and add ${params?.count} models`;
      if (key === 'compact.inventorySaveFailedAfterCredentials') return `Connection information was saved, but the model list was not saved: ${params?.error}. Check and retry.`;
      if (key === 'form.reasoningEffortPinned') return `form.reasoningEffortPinned:${params?.level}`;
      if (key === 'modelSelection.info') {
        return 'modelSelection.info';
      }
      const translations: Record<string, string> = {
        pageTitle: 'Models',
        pageDescription: 'Manage providers',
        addProvider: 'Add Provider',
        providerAdded: 'Provider added',
        'providerList.empty': 'No providers',
        'providerList.emptyHint': 'Add one to get started',
        'providerList.addProvider': 'Add First Provider',
        'form.model': 'Model',
        'form.done': 'Done',
        'wizard.saveProvider': 'Save Provider',
        'form.providerType': 'Provider Type',
        'form.selectProvider': 'Select Provider...',
        'form.baseUrlOptional': '(optional, leave empty for default)',
        'form.baseUrlRequired': 'Please enter Base URL',
        'form.apiKeyOptional': '(optional, leave empty for no-auth gateways)',
        'form.apiKeyOptionalHint': 'Leave empty for no-auth gateway',
        'form.apiKeyKeepExisting': 'Leave blank to keep the existing API key',
        'form.searchProvider': 'Search providers...',
        'form.noResults': 'No results',
        'form.alreadyAdded': 'Already added',
        'form.save': 'Save',
        'form.configure': 'Configure',
        'form.delete': 'Delete',
        'form.providerName': 'Provider Name',
        'form.retry': 'Retry',
      };
      return translations[key] ?? key;
    },
    i18n: {
      language: 'en-US',
    },
  }),
}));

vi.mock('@/hooks/useProviders', () => ({
  useProviders: mocks.useProviders,
}));

vi.mock('@/contexts/AuthContext', () => ({
  useAuth: () => ({ user: mocks.authUser }),
}));

beforeEach(() => {
  mocks.authUser = { role: 'admin' };
  mocks.getModelInventory.mockResolvedValue({ data: { models: [] } });
  mocks.saveModelInventory.mockResolvedValue({ data: { added: [], skipped: [], failed: [] } });
  mocks.checkKey.mockResolvedValue({ data: { status: 'valid', code: 'key_valid' } });
  mocks.discoverModels.mockResolvedValue({ data: {
    source: 'api', status: 'success', code: 'models_discovered', message: 'Ready',
    fetched_at: '2026-10-21T08:00:00Z', truncated: false,
    models: [{ id: 'remote/chat-model', name: 'Remote Chat', already_added: false, selectable: true }],
  } });
  mocks.importModels.mockResolvedValue({ data: { added: ['remote/chat-model'], skipped: [], failed: [] } });
  mocks.getModelSettings.mockResolvedValue({ data: { enabled: true, default_parameters: {} } });
  mocks.listModelSettings.mockResolvedValue({ data: { settings: [], total: 0 } });
  mocks.updateModelSettings.mockResolvedValue({ data: {} });
});

vi.mock('@/hooks/useSSE', () => ({
  useSSE: (options: { onReconnect?: () => void }) => {
    mocks.sseOptions = options;
  },
}));

vi.mock('@/components/common/Toast', () => ({
  useToast: () => mocks.toast,
}));

vi.mock('@/components/common/PageHeader', () => ({
  default: ({ action }: { action?: React.ReactNode }) => <div>{action}</div>,
}));

vi.mock('@/components/common/LoadingSpinner', () => ({
  default: () => <div>Loading...</div>,
}));

vi.mock('@/components/common/EmptyState', () => ({
  default: ({ title, description }: { title?: React.ReactNode; description?: React.ReactNode }) => (
    <div>
      <div>{title}</div>
      <div>{description}</div>
    </div>
  ),
}));

vi.mock('@/components/common/EntitySheet', () => ({
  default: ({
    open,
    children,
    submitDisabled,
    submitLabel,
    onSubmit,
    onClose,
    readOnly,
  }: {
    open?: boolean;
    children?: React.ReactNode;
    submitDisabled?: boolean;
    submitLabel?: React.ReactNode;
    onSubmit?: () => void;
    onClose?: () => void;
    readOnly?: boolean;
  }) => open ? (
    <div data-testid="entity-sheet" data-read-only={readOnly ? 'true' : undefined}>
      <div>{children}</div>
      <button type="button" aria-label="Close sheet" onClick={onClose}>Close</button>
      {!readOnly && <button type="button" disabled={submitDisabled} onClick={onSubmit}>
        {submitLabel}
      </button>}
    </div>
  ) : null,
}));

vi.mock('@/api/provider', () => ({
  providerAPI: {
    getCredentials: mocks.getCredentials,
    revealCredentials: mocks.revealCredentials,
    setCredentials: mocks.setCredentials,
    testCredentials: mocks.testCredentials,
    discoverModels: mocks.discoverModels,
    importModels: mocks.importModels,
    getModelInventory: mocks.getModelInventory,
    saveModelInventory: mocks.saveModelInventory,
    checkKey: mocks.checkKey,
  },
  modelV2API: {
    listDefinitions: mocks.listDefinitions,
    createDefinition: mocks.createDefinition,
    deleteDefinition: mocks.deleteDefinition,
  },
  usageAPI: {
    getSummary: mocks.getSummary,
  },
  customAPI: {
    createProvider: mocks.createProvider,
  },
  modelSettingsAPI: {
    list: mocks.listModelSettings,
    get: mocks.getModelSettings,
    update: mocks.updateModelSettings,
  },
  catalogAPI: {
    list: mocks.catalogList,
  },
  defaultModelAPI: {
    getResolved: mocks.getResolved,
    getFallbacks: mocks.getFallbacks,
    setFallbacks: mocks.setFallbacks,
    delete: mocks.deleteDefault,
    set: vi.fn(),
  },
}));

describe('ModelPage add provider dialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();

    mocks.useProviders.mockReturnValue({
      providers: [],
      connectedIds: [],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({ data: null });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.setFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models: [] } });
    mocks.catalogList.mockResolvedValue({
      data: {
        providers: [
          {
            id: 'threatbook-cn-llm',
            name: 'ThreatBook-cn-llm',
            description: 'ThreatBook China LLM Service',
            credential_schemas: [{
              auth_method: 'api_key',
              fields: [{
                name: 'api_key',
                label: 'API Key',
                type: 'secret',
                required: true,
                placeholder: 'Paste ThreatBook CN LLM API Key',
              }],
            }],
            env_vars: [],
            default_base_url: 'https://llm.threatbook.cn/v1',
            model_count: 1,
            models: [{
              id: 'deepseek-v4-flash-0731',
              name: 'deepseek-v4-flash-0731',
              model_type: 'llm',
              status: 'active',
              capabilities: {
                supports_tools: true,
                supports_vision: false,
                supports_reasoning: true,
                supports_streaming: true,
              },
            }],
            allow_multiple: false,
          },
          {
            id: 'threatbook-io-llm',
            name: 'ThreatBook-io-llm',
            description: 'ThreatBook International LLM Service',
            credential_schemas: [{
              auth_method: 'api_key',
              fields: [{
                name: 'api_key',
                label: 'API Key',
                type: 'secret',
                required: true,
                placeholder: 'Paste ThreatBook IO LLM API Key',
              }],
            }],
            env_vars: [],
            default_base_url: 'https://llm.threatbook.cn/v1',
            model_count: 1,
            models: [{
              id: 'deepseek-v4-flash-0731',
              name: 'deepseek-v4-flash-0731',
              model_type: 'llm',
              status: 'active',
              capabilities: {
                supports_tools: true,
                supports_vision: false,
                supports_reasoning: true,
                supports_streaming: true,
              },
            }],
            allow_multiple: false,
          },
          {
            id: 'openai-compatible',
            name: 'OpenAI Compatible',
            description: 'Compatible endpoint',
            credential_schemas: [],
            env_vars: [],
            default_base_url: 'https://api.example.com/v1',
            model_count: 0,
            models: [],
            allow_multiple: true,
            tls_configurable: true,
          },
        ],
      },
    });
    mocks.createProvider.mockResolvedValue({
      data: {
        id: 'custom-my-api',
      },
    });
  });

  it('keeps ThreatBook CN and IO providers separate and shows a shared free key link', async () => {
    const user = userEvent.setup();

    renderWithRouter(<ModelPage />);

    await user.click(screen.getByRole('button', { name: 'Add Provider' }));

    expect(await screen.findByRole('button', { name: /ThreatBook-cn-llm/i })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /ThreatBook-io-llm/i })).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /ThreatBook-cn-llm/i }));
    let keyLink = screen.getByRole('link', { name: 'form.claimFreeKey' });
    expect(keyLink).toHaveAttribute('href', 'https://portal.agentflocks.com/');

    await user.click(screen.getByRole('button', { name: /ThreatBook-cn-llm/i }));
    await user.click(screen.getByRole('button', { name: /ThreatBook-io-llm/i }));
    keyLink = screen.getByRole('link', { name: 'form.claimFreeKey' });
    expect(keyLink).toHaveAttribute('href', 'https://portal.agentflocks.com/');
  });

  it('shows searchable providers immediately and preserves a draft when returning to the same provider', async () => {
    const user = userEvent.setup(); renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    expect(await screen.findByRole('button', { name: 'OpenAI Compatible', exact: true })).toBeVisible();
    const search = screen.getByRole('searchbox', { name: 'Search providers...' });
    await user.type(search, 'International');
    expect(screen.queryByRole('button', { name: 'ThreatBook-cn-llm', exact: true })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'ThreatBook-io-llm', exact: true })).toBeVisible();
    await user.clear(search);
    await user.click(screen.getByRole('button', { name: 'ThreatBook-cn-llm', exact: true }));
    await user.type(screen.getByPlaceholderText('Paste ThreatBook CN LLM API Key'), 'draft-key');
    await user.click(screen.getByRole('button', { name: 'discovery.title' }));
    expect(await screen.findByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    await user.click(screen.getByRole('button', { name: /ThreatBook-cn-llm/ }));
    expect(screen.getByRole('button', { name: 'Save and add 1 models' })).toBeDisabled();
    await user.click(screen.getByRole('button', { name: 'providerPicker.back' }));
    expect(screen.getByPlaceholderText('Paste ThreatBook CN LLM API Key')).toHaveValue('draft-key');
    expect(screen.getByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    await user.click(screen.getByRole('button', { name: /ThreatBook-cn-llm/ }));
    await user.click(screen.getByRole('button', { name: 'ThreatBook-cn-llm', exact: true }));
    expect(screen.getByPlaceholderText('Paste ThreatBook CN LLM API Key')).toHaveValue('draft-key');
    expect(screen.getByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    expect(mocks.setCredentials).not.toHaveBeenCalled();
  });

  it('recovers from a failed catalog request without leaving an empty selector', async () => {
    mocks.catalogList.mockRejectedValueOnce(new Error('Catalog unavailable'));
    const user = userEvent.setup(); renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('providerPicker.loadFailed');
    await user.click(screen.getByRole('button', { name: 'providerList.retry' }));
    expect(await screen.findByRole('button', { name: 'OpenAI Compatible', exact: true })).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'OpenAI Compatible', exact: true }));
    expect(screen.getByPlaceholderText('e.g. SiliconFlow, LM Studio, My API')).toBeVisible();
  });

  it('reads the token usage again while older history is still being counted', async () => {
    const usage = (running: boolean, total: number) => ({
      data: {
        backfill_running: running,
        summary: {
          total_tokens: total, total_input_tokens: total, total_output_tokens: 0, total_cost: 0,
          total_requests: 1, currency: 'USD', cost_by_currency: [],
        },
        by_provider: [], by_model: [], daily: [],
      },
    });
    mocks.getSummary.mockResolvedValueOnce(usage(true, 0)).mockResolvedValue(usage(false, 34));
    renderWithRouter(<ModelPage />);
    await waitFor(() => expect(mocks.getSummary).toHaveBeenCalledTimes(1));
    vi.useFakeTimers();
    try {
      await act(async () => {
        await vi.advanceTimersByTimeAsync(5_000);
      });
      expect(mocks.getSummary).toHaveBeenCalledTimes(2);
      // Counting is done: no more reads.
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      expect(mocks.getSummary).toHaveBeenCalledTimes(2);
    } finally {
      vi.useRealTimers();
    }
  });

  it('reloads providers after the event stream reconnects', async () => {
    renderWithRouter(<ModelPage />);
    await waitFor(() => expect(mocks.sseOptions?.onReconnect).toEqual(expect.any(Function)));
    vi.useFakeTimers();
    try {
      // provider.updated events sent while the stream was down are not replayed.
      mocks.sseOptions!.onReconnect!();
      vi.advanceTimersByTime(600);
      expect(mocks.refetch).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('blocks openai-compatible creation until Base URL is filled and submits once provided', async () => {
    const user = userEvent.setup();

    renderWithRouter(<ModelPage />);

    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    expect(await screen.findByTestId('entity-sheet')).toBeInTheDocument();

    await user.click(await screen.findByRole('button', { name: /OpenAI Compatible/i }));

    expect(screen.queryByText('(optional, leave empty for default)')).not.toBeInTheDocument();

    const saveButton = screen.getByRole('button', { name: 'Save Provider' });
    const baseUrlInput = screen.getByPlaceholderText('https://api.example.com/v1');

    await user.type(
      screen.getByPlaceholderText('e.g. SiliconFlow, LM Studio, My API'),
      'My API',
    );

    expect(saveButton).toBeEnabled();

    await user.clear(baseUrlInput);
    expect(saveButton).toBeDisabled();
    expect(mocks.createProvider).not.toHaveBeenCalled();

    await user.type(baseUrlInput, 'https://gateway.example.com/v1');

    expect(saveButton).toBeEnabled();

    await user.click(saveButton);

    await waitFor(() => {
      expect(mocks.createProvider).toHaveBeenCalledWith({
        name: 'My API',
        base_url: 'https://gateway.example.com/v1',
        api_key: 'not-needed',
        description: 'Compatible endpoint',
        skip_catalog_bootstrap: true,
        verify_ssl: true,
        ca_cert: '',
      });
    });
  });

  it('creates an internal gateway with its certificate checks off', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /OpenAI Compatible/i }));
    await user.type(screen.getByPlaceholderText('e.g. SiliconFlow, LM Studio, My API'), 'Corp GW');
    const baseUrlInput = screen.getByPlaceholderText('https://api.example.com/v1');
    await user.clear(baseUrlInput);
    await user.type(baseUrlInput, 'https://llm-gw.corp.internal/v1');

    await user.click(screen.getByRole('switch', { name: 'form.tls.verify' }));
    await user.click(screen.getByRole('button', { name: 'Save Provider' }));

    await waitFor(() => expect(mocks.createProvider).toHaveBeenCalledWith({
      name: 'Corp GW',
      base_url: 'https://llm-gw.corp.internal/v1',
      api_key: 'not-needed', // secret-guard: allow (test value)
      description: 'Compatible endpoint',
      skip_catalog_bootstrap: true,
      verify_ssl: false,
      ca_cert: '',
    }));
  });

  it('checks a new gateway with its own SSL settings, not those saved for another gateway', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /OpenAI Compatible/i }));
    const baseUrlInput = screen.getByPlaceholderText('https://api.example.com/v1');
    await user.clear(baseUrlInput);
    await user.type(baseUrlInput, 'https://llm-gw2.corp.internal/v1');
    await user.click(screen.getByRole('button', { name: 'compact.check' }));
    await waitFor(() => expect(mocks.checkKey).toHaveBeenCalledWith('openai-compatible', expect.objectContaining({
      base_url: 'https://llm-gw2.corp.internal/v1', verify_ssl: true, ca_cert: '',
    })));
  });

  it('offers no SSL settings for a provider whose client ignores them', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /ThreatBook-cn-llm/i }));
    expect(screen.queryByRole('switch', { name: 'form.tls.verify' })).not.toBeInTheDocument();
  });

  it('shows why the backend refused the API key instead of the HTTP status', async () => {
    const user = userEvent.setup();
    mocks.createProvider.mockRejectedValue(Object.assign(
      new Error('Request failed with status code 422'),
      { response: { status: 422, data: { error: 'HTTPException', message: 'API Key 只能包含英文字母、数字和英文符号' } } },
    ));

    renderWithRouter(<ModelPage />);

    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /OpenAI Compatible/i }));
    await user.type(screen.getByPlaceholderText('e.g. SiliconFlow, LM Studio, My API'), 'My API');
    await user.type(screen.getByPlaceholderText('https://api.example.com/v1'), 'https://gateway.example.com/v1');
    await user.click(screen.getByRole('button', { name: 'Save Provider' }));

    await waitFor(() => {
      expect(mocks.toast.error).toHaveBeenCalledWith('configFailed', 'API Key 只能包含英文字母、数字和英文符号');
    });
  });

  async function openThreatBook(user: ReturnType<typeof userEvent.setup>) {
    renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /ThreatBook-cn-llm/ }));
    await user.type(screen.getByPlaceholderText('Paste ThreatBook CN LLM API Key'), 'draft-key');
  }

  it('checks the key independently without fetching or saving any model', async () => {
    const user = userEvent.setup(); await openThreatBook(user);
    await user.click(screen.getByRole('button', { name: 'compact.check' }));
    expect(await screen.findByText('compact.keyCodes.key_valid')).toBeInTheDocument();
    expect(mocks.checkKey).toHaveBeenCalledWith('threatbook-cn-llm', { api_key: 'draft-key', base_url: 'https://llm.threatbook.cn/v1' });
    expect(mocks.discoverModels).not.toHaveBeenCalled();
    expect(mocks.setCredentials).not.toHaveBeenCalled();
    expect(mocks.importModels).not.toHaveBeenCalled();
  });

  it('uses compact switches and saves an empty selection without importing models', async () => {
    const user = userEvent.setup(); await openThreatBook(user);
    await user.click(screen.getByRole('button', { name: 'discovery.title' }));
    expect(await screen.findByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    expect(screen.queryByText('form.contextWindow')).not.toBeInTheDocument();
    expect(screen.queryByText('discovery.filtersTitle')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'compact.selectNone' }));
    await user.click(screen.getByRole('button', { name: 'Save Provider' }));
    await waitFor(() => expect(mocks.setCredentials).toHaveBeenCalled());
    expect(mocks.importModels).not.toHaveBeenCalled();
    expect(mocks.testCredentials).not.toHaveBeenCalled();
  });

  it('retries a hand-typed Azure deployment whose first import failed', async () => {
    mocks.catalogList.mockResolvedValue({ data: { providers: [{
      id: 'azure-openai', name: 'Azure OpenAI', description: 'Azure deployments',
      credential_schemas: [{ auth_method: 'api_key', fields: [{
        name: 'api_key', label: 'API Key', type: 'secret', required: true, placeholder: 'Paste Azure key',
      }] }],
      env_vars: [], default_base_url: '', model_count: 0, models: [], allow_multiple: false,
    }] } });
    mocks.importModels.mockRejectedValueOnce(new Error('upstream timeout'));
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);
    await user.click(screen.getByRole('button', { name: 'Add Provider' }));
    await user.click(await screen.findByRole('button', { name: /Azure OpenAI/ }));
    await user.type(screen.getByPlaceholderText('Paste Azure key'), 'azure-key');
    await user.type(screen.getByPlaceholderText('https://api.example.com/v1'), 'https://res.openai.azure.com');
    await user.type(screen.getByPlaceholderText('form.azureDeploymentPlaceholder'), 'prod-gpt4');
    await user.click(screen.getByRole('button', { name: 'Save and add 1 models' }));

    await user.click(await screen.findByRole('button', { name: 'discovery.retryFailed' }));

    await waitFor(() => expect(mocks.importModels).toHaveBeenCalledTimes(2));
    expect(mocks.importModels).toHaveBeenLastCalledWith('azure-openai', [expect.objectContaining({ id: 'prod-gpt4' })]);
  });

  it('imports chosen models with Auto limits only after saving the provider', async () => {
    const user = userEvent.setup(); await openThreatBook(user);
    await user.click(screen.getByRole('button', { name: 'discovery.title' }));
    await user.click(await screen.findByRole('button', { name: 'compact.editModel remote/chat-model' }));
    const editor = within(screen.getByRole('group', { name: 'compact.editModel' }));
    expect(editor.getAllByPlaceholderText('Auto')).toHaveLength(2);
    await user.click(editor.getByRole('button', { name: 'compact.apply' }));
    expect(mocks.importModels).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Save and add 1 models' }));
    await waitFor(() => expect(mocks.importModels).toHaveBeenCalledWith('threatbook-cn-llm', [expect.objectContaining({ id: 'remote/chat-model', context_window: undefined, max_output_tokens: undefined })]));
    expect(mocks.setCredentials.mock.invocationCallOrder[0]).toBeLessThan(mocks.importModels.mock.invocationCallOrder[0]);
  });
});

describe('ModelPage configure provider dialog', () => {
  const provider = {
    id: 'openai',
    name: 'OpenAI',
    source: 'config',
    env: [],
    key: null,
    options: {},
    models: {},
    configured: true,
    modelCount: 1,
    category: 'connected',
  };
  const model = {
    id: 'gpt-4o',
    name: 'GPT-4o',
    provider_id: 'openai',
    model_type: 'chat',
    status: 'active',
    capabilities: {
      features: [],
      supports_streaming: true,
      supports_tools: true,
    },
  };

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.useProviders.mockReturnValue({
      providers: [provider],
      connectedIds: ['openai'],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({ data: null });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.setFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model], total: 1 } });
    mocks.catalogList.mockResolvedValue({
      data: {
        providers: [{ id: 'openai', models: [] }],
      },
    });
    mocks.getCredentials.mockResolvedValue({
      data: {
        secret_id: 'openai_llm_key',
        api_key: null,
        api_key_masked: 'sk-***1234',
        base_url: 'https://old.example.com/v1',
        has_credential: true,
      },
    });
    mocks.revealCredentials.mockResolvedValue({
      data: {
        secret_id: 'openai_llm_key',
        api_key: 'sk-existing-secret-1234',
        api_key_masked: 'sk-***1234',
        base_url: 'https://old.example.com/v1',
        has_credential: true,
      },
    });
    mocks.getModelInventory.mockResolvedValue({ data: { models: [{ id: 'gpt-4o', name: 'GPT-4o', enabled: true }] } });
    mocks.setCredentials.mockResolvedValue({ data: { success: true } });
    mocks.testCredentials.mockResolvedValue({
      data: {
        success: true,
        message: 'ok',
        model_id: 'gpt-4o',
        question: 'ping',
        answer: 'pong',
        latency_ms: 10,
      },
    });
  });

  async function openConfigureDialog(user: ReturnType<typeof userEvent.setup>) {
    renderWithRouter(<ModelPage />);
    await user.click(await screen.findByTitle('Configure'));
    expect(await screen.findByTestId('entity-sheet')).toBeInTheDocument();
    expect(mocks.getCredentials).toHaveBeenCalledWith('openai');
    expect(mocks.revealCredentials).not.toHaveBeenCalled();
    expect(screen.getByLabelText('API Key')).toHaveAttribute('type', 'password');
    expect(screen.queryByTitle('form.show')).not.toBeInTheDocument();
  }

  async function openAddModelDialog(user: ReturnType<typeof userEvent.setup>) {
    await user.click(await screen.findByRole('button', { name: 'addModel' }));
    return within(await screen.findByTestId('entity-sheet'));
  }

  it('keeps key checking separate from fetching and never persists the draft during a check', async () => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    await user.clear(screen.getByLabelText('API Key')); await user.type(screen.getByLabelText('API Key'), 'draft-key');
    await user.click(screen.getByRole('button', { name: 'compact.check' }));
    expect(await screen.findByText('compact.keyCodes.key_valid')).toBeInTheDocument();
    expect(mocks.checkKey).toHaveBeenCalledWith('openai', { api_key: 'draft-key', base_url: 'https://old.example.com/v1' });
    expect(mocks.discoverModels).not.toHaveBeenCalled(); expect(mocks.setCredentials).not.toHaveBeenCalled();
  });

  it('lets saved models be selected and unselected together and persists off without deletion', async () => {
    mocks.saveModelInventory.mockImplementation(async (_id: string, draft: { models: { enabled: boolean }[] }) => {
      const enabled = draft.models[0].enabled;
      mocks.listModelSettings.mockResolvedValue({ data: { settings: [{ provider_id: 'openai', model_id: 'gpt-4o', enabled, default_parameters: {} }], total: 1 } });
      mocks.getModelInventory.mockResolvedValue({ data: { models: [{ id: 'gpt-4o', name: 'GPT-4o', enabled }] } });
      return { data: { added: [], skipped: [], failed: [] } };
    });
    const user = userEvent.setup(); await openConfigureDialog(user);
    expect(await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' })).toBeChecked();
    await user.click(screen.getByRole('button', { name: 'compact.selectNone' }));
    expect(screen.getByRole('switch', { name: 'compact.enableModel gpt-4o' })).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: 'compact.selectAll' }));
    expect(screen.getByRole('switch', { name: 'compact.enableModel gpt-4o' })).toBeChecked();
    await user.click(screen.getByRole('button', { name: 'compact.selectNone' }));
    expect(mocks.saveModelInventory).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.saveModelInventory).toHaveBeenCalledWith('openai', { models: [expect.objectContaining({ id: 'gpt-4o', enabled: false })], deleted: [] }));
    expect(mocks.deleteDefinition).not.toHaveBeenCalled();
    expect(await screen.findByText('detail.addModelHint')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'detail.modelList (0)' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'GPT-4o' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'detail.batchTest' })).toBeDisabled();

    await user.click(screen.getByTitle('Configure'));
    expect(await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' })).not.toBeChecked();
    await user.click(screen.getByRole('button', { name: 'compact.selectAll' }));
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    expect(await screen.findByRole('heading', { name: 'GPT-4o' })).toBeInTheDocument();
    expect(screen.queryByText('detail.addModelHint')).not.toBeInTheDocument();
  });

  it('shows only enabled models and removes their test results when the last model is switched off', async () => {
    const hiddenModel = { ...model, id: 'hidden-model', name: 'Hidden Model' };
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model, hiddenModel], total: 2 } });
    mocks.listModelSettings.mockResolvedValue({ data: {
      settings: [{ provider_id: 'openai', model_id: 'hidden-model', enabled: false, default_parameters: {} }],
      total: 1,
    } });
    const user = userEvent.setup(); renderWithRouter(<ModelPage />);
    expect(await screen.findByRole('heading', { name: 'GPT-4o' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Hidden Model' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'detail.modelList (1)' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'detail.batchTest' }));
    expect(await screen.findByText('10ms')).toBeInTheDocument();
    expect(mocks.testCredentials).toHaveBeenCalledTimes(1);
    expect(mocks.testCredentials).toHaveBeenCalledWith('openai', 'gpt-4o');
    await user.click(screen.getByTitle('status.disabled'));
    expect(await screen.findByText('detail.addModelHint')).toBeInTheDocument();
    expect(screen.queryByText('10ms')).not.toBeInTheDocument();
    expect(screen.queryByText(/detail\.success/)).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Hidden Model' })).not.toBeInTheDocument();
  });

  it('reads the switches of all models with one settings request', async () => {
    const models = Array.from({ length: 30 }, (_, index) => ({ ...model, id: `model-${index}`, name: `Model ${index}` }));
    mocks.listDefinitions.mockResolvedValue({ data: { models, total: models.length } });
    mocks.listModelSettings.mockResolvedValue({ data: {
      settings: [
        { provider_id: 'openai', model_id: 'model-3', enabled: false, default_parameters: {} },
        { provider_id: 'openai', model_id: 'model-4', enabled: true, default_parameters: { temperature: 0.1 } },
      ],
      total: 2,
    } });
    renderWithRouter(<ModelPage />);

    expect(await screen.findByRole('heading', { name: 'detail.modelList (29)' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Model 3' })).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Model 4' })).toBeInTheDocument();
    expect(mocks.listModelSettings).toHaveBeenCalledTimes(1);
    expect(mocks.listModelSettings).toHaveBeenCalledWith('openai');
    expect(mocks.getModelSettings).not.toHaveBeenCalled();
  });

  it('lists no model as on when the switches cannot be read', async () => {
    const second = { ...model, id: 'gpt-4o-mini', name: 'GPT-4o mini' };
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model, second], total: 2 } });
    mocks.listModelSettings.mockRejectedValue(new Error('network down'));
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('detail.settingsUnavailable')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'detail.modelList (0)' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'GPT-4o' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'GPT-4o mini' })).not.toBeInTheDocument();
  });

  it('keeps the switches already read when reading them again fails', async () => {
    const hiddenModel = { ...model, id: 'hidden-model', name: 'Hidden Model' };
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model, hiddenModel], total: 2 } });
    mocks.listModelSettings.mockResolvedValueOnce({ data: {
      settings: [{ provider_id: 'openai', model_id: 'hidden-model', enabled: false, default_parameters: {} }],
      total: 1,
    } });
    renderWithRouter(<ModelPage />);
    expect(await screen.findByRole('heading', { name: 'GPT-4o' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Hidden Model' })).not.toBeInTheDocument();

    // The page reads the switches again after the event stream reconnects; that read fails.
    mocks.listModelSettings.mockRejectedValue(new Error('network down'));
    act(() => mocks.sseOptions!.onReconnect!());

    expect(await screen.findByText('detail.settingsUnavailable', {}, { timeout: 3000 })).toBeInTheDocument();
    expect(mocks.listModelSettings).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('heading', { name: 'GPT-4o' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Hidden Model' })).not.toBeInTheDocument();
  });

  it('applies Auto and explicit model edits on provider save and deletes only through trash', async () => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await user.click(await screen.findByRole('button', { name: 'compact.editModel gpt-4o' }));
    const editor = within(screen.getByRole('group', { name: 'compact.editModel' }));
    expect(screen.getByRole('button', { name: 'compact.save' })).toBeDisabled();
    expect(editor.getAllByPlaceholderText('Auto')).toHaveLength(2);
    await user.type(editor.getByRole('spinbutton', { name: 'form.maxOutput' }), '8192');
    await user.click(editor.getByRole('button', { name: 'compact.apply' }));
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.saveModelInventory).toHaveBeenCalledWith('openai', { models: [expect.objectContaining({ id: 'gpt-4o', context_window: null, max_output_tokens: 8192, edited: true })], deleted: [] }));
  });

  it('keeps the SSL settings away from a provider whose client ignores them', async () => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    expect(screen.queryByRole('switch', { name: 'form.tls.verify' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.setCredentials).toHaveBeenCalledTimes(1));
    expect(mocks.setCredentials.mock.calls[0][1]).not.toHaveProperty('verify_ssl');
    expect(mocks.setCredentials.mock.calls[0][1]).not.toHaveProperty('ca_cert');
  });

  it('checks the gateway with unsaved SSL settings and saves only what changed', async () => {
    mocks.getCredentials.mockResolvedValue({
      data: {
        secret_id: 'openai_llm_key', // secret-guard: allow (test value)
        api_key: undefined, // secret-guard: allow (test value)
        api_key_masked: 'sk-***1234', // secret-guard: allow (test value)
        base_url: 'https://gateway.internal/v1',
        has_credential: true,
        verify_ssl: true,
        ca_cert: '{env:CORP_CA}',
        tls_configurable: true,
      },
    });
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    const verify = screen.getByRole('switch', { name: 'form.tls.verify' });
    expect(verify).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByLabelText(/form\.tls\.caCert/)).toHaveValue('{env:CORP_CA}');

    await user.click(screen.getByRole('button', { name: 'compact.check' }));
    expect(mocks.checkKey).toHaveBeenLastCalledWith('openai', { api_key: undefined, base_url: 'https://gateway.internal/v1' }); // secret-guard: allow (test value)

    await user.click(verify);
    expect(screen.getByRole('note')).toHaveTextContent('form.tls.disabledWarning');
    await user.click(screen.getByRole('button', { name: 'compact.check' }));
    expect(mocks.checkKey).toHaveBeenLastCalledWith('openai', {
      api_key: undefined, base_url: 'https://gateway.internal/v1', verify_ssl: false, // secret-guard: allow (test value)
    });

    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.setCredentials).toHaveBeenCalledTimes(1));
    const saved = mocks.setCredentials.mock.calls[0][1];
    expect(saved).toMatchObject({ verify_ssl: false });
    expect(saved).not.toHaveProperty('ca_cert');
  });

  it('saves a pasted CA certificate', async () => {
    mocks.getCredentials.mockResolvedValue({
      data: {
        secret_id: 'openai_llm_key', api_key: undefined, api_key_masked: 'sk-***1234', // secret-guard: allow (test value)
        base_url: 'https://gateway.internal/v1', has_credential: true, verify_ssl: true, ca_cert: null, tls_configurable: true,
      },
    });
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    await user.type(screen.getByLabelText(/form\.tls\.caCert/), '/etc/pki/corp-ca.pem');
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.setCredentials).toHaveBeenCalledTimes(1));
    expect(mocks.setCredentials.mock.calls[0][1]).toMatchObject({ ca_cert: '/etc/pki/corp-ca.pem' });
    expect(mocks.setCredentials.mock.calls[0][1]).not.toHaveProperty('verify_ssl');
  });

  it('saves without the key the dialog opened with, so a key rotated meanwhile is kept', async () => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    expect(screen.getByLabelText('API Key')).toHaveValue('');
    expect(screen.getByLabelText('API Key')).toHaveAttribute('placeholder', 'sk-***1234');
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.setCredentials).toHaveBeenCalledTimes(1));
    expect(mocks.setCredentials.mock.calls[0][1].api_key).toBeUndefined();
    expect(mocks.setCredentials).toHaveBeenCalledWith('openai', expect.objectContaining({ base_url: 'https://old.example.com/v1' }));
  });

  it('stages explicit deletion until save and keeps failures visible for retry', async () => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await user.click(await screen.findByRole('button', { name: 'compact.deleteModel gpt-4o' }));
    expect(mocks.saveModelInventory).not.toHaveBeenCalled();
    mocks.saveModelInventory.mockRejectedValueOnce(new Error('Inventory save failed'));
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Inventory save failed');
    expect(mocks.saveModelInventory).toHaveBeenLastCalledWith('openai', { models: [], deleted: ['gpt-4o'] });
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.saveModelInventory).toHaveBeenCalledTimes(2));
  });

  it.each(['key', 'url'])('retains explicit model deletions after changing the %s before saving', async (field) => {
    const user = userEvent.setup(); await openConfigureDialog(user);
    await user.click(await screen.findByRole('button', { name: 'compact.deleteModel gpt-4o' }));
    expect(screen.queryByRole('switch', { name: 'compact.enableModel gpt-4o' })).not.toBeInTheDocument();
    if (field === 'key') {
      await user.clear(screen.getByLabelText('API Key')); await user.type(screen.getByLabelText('API Key'), 'new-key');
    } else {
      await user.type(screen.getByPlaceholderText('https://api.example.com/v1'), '/');
    }
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.saveModelInventory).toHaveBeenCalledWith('openai', { models: [], deleted: ['gpt-4o'] }));
    expect(mocks.setCredentials).toHaveBeenCalledWith('openai', expect.objectContaining(field === 'key'
      ? { api_key: 'new-key' } : { base_url: 'https://old.example.com/v1/' }));
  });

  it('identifies the saved connection and failed inventory with the field error, then allows retry', async () => {
    mocks.saveModelInventory.mockRejectedValueOnce({ response: { data: {
      error: 'ValidationError', message: 'Request validation failed',
      details: [{ loc: ['body', 'models', 0, 'name'], msg: 'Invalid model name' }],
    } } });
    const user = userEvent.setup(); await openConfigureDialog(user);
    await screen.findByRole('switch', { name: 'compact.enableModel gpt-4o' });
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Connection information was saved, but the model list was not saved: models.0.name: Invalid model name');
    expect(mocks.setCredentials).toHaveBeenCalledTimes(1);
    expect(mocks.toast.success).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'compact.save' }));
    await waitFor(() => expect(mocks.saveModelInventory).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(mocks.toast.success).toHaveBeenCalled());
  });

  it('offers an empty provider independent key checking and compact discovery', async () => {
    mocks.getModelInventory.mockResolvedValue({ data: { models: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models: [], total: 0 } });
    const user = userEvent.setup(); await openConfigureDialog(user);
    await waitFor(() => expect(screen.getByRole('button', { name: 'compact.save' })).toBeEnabled());
    await user.click(screen.getByRole('button', { name: 'discovery.title' }));
    expect(await screen.findByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    expect(mocks.setCredentials).not.toHaveBeenCalled(); expect(mocks.saveModelInventory).not.toHaveBeenCalled();
  });

  it('keeps the automatic add-model list compact and manual fields available', async () => {
    const user = userEvent.setup(); renderWithRouter(<ModelPage />);
    expect(screen.queryByRole('button', { name: 'discovery.title' })).not.toBeInTheDocument();
    const sheet = await openAddModelDialog(user);
    await user.click(await sheet.findByRole('button', { name: 'compact.refresh' }));
    expect(await sheet.findByRole('switch', { name: 'compact.enableModel remote/chat-model' })).toBeChecked();
    expect(sheet.queryByText('discovery.filtersTitle')).not.toBeInTheDocument();
    await user.click(sheet.getByRole('tab', { name: 'discovery.manual' }));
    expect(sheet.getByText('form.modelId')).toBeVisible();
    expect(mocks.setCredentials).not.toHaveBeenCalled();
  });

  async function submitHandTypedModel(user: ReturnType<typeof userEvent.setup>) {
    renderWithRouter(<ModelPage />);
    const sheet = await openAddModelDialog(user);
    await user.click(sheet.getByRole('tab', { name: 'discovery.manual' }));
    await user.type(sheet.getByPlaceholderText('model-id'), 'dup-model');
    await user.type(sheet.getByPlaceholderText('model-name'), 'Dup Model');
    await user.click(sheet.getByRole('button', { name: 'form.addModelBtn' }));
    return sheet;
  }

  it('says why a hand-typed model was refused instead of the bare status code', async () => {
    mocks.createDefinition.mockRejectedValue(backendError(409, '模型 dup-model 已存在'));
    const user = userEvent.setup(); await submitHandTypedModel(user);
    await waitFor(() => expect(mocks.toast.error).toHaveBeenCalledWith('operationFailed', '模型 dup-model 已存在'));
  });

  it('says why the check of a hand-typed model failed, and keeps its own wording when the service gives no reason', async () => {
    mocks.createDefinition.mockResolvedValue({ data: { id: 'dup-model' } });
    mocks.testCredentials.mockRejectedValue(backendError(502, '上游模型服务拒绝了这个模型'));
    const user = userEvent.setup(); const sheet = await submitHandTypedModel(user);
    expect(await sheet.findByText('上游模型服务拒绝了这个模型')).toBeInTheDocument();
  });

  it('does not show the transport error for a failed check the service gave no reason for', async () => {
    mocks.createDefinition.mockResolvedValue({ data: { id: 'dup-model' } });
    mocks.testCredentials.mockRejectedValue(new Error('Network Error'));
    const user = userEvent.setup(); const sheet = await submitHandTypedModel(user);
    expect(await sheet.findByText('Request failed')).toBeInTheDocument();
    expect(sheet.queryByText('Network Error')).not.toBeInTheDocument();
  });
});

describe('ModelPage member access', () => {
  const provider = {
    id: 'threatbook-cn-llm',
    name: 'ThreatBook-cn-llm',
    source: 'config',
    env: [],
    key: null,
    options: {},
    models: {},
    configured: true,
    modelCount: 1,
    category: 'connected',
  };
  const model = {
    id: 'deepseek-v4-flash',
    name: 'deepseek-v4-flash',
    provider_id: 'threatbook-cn-llm',
    model_type: 'llm',
    status: 'active',
    capabilities: {
      features: [],
      supports_streaming: true,
      supports_tools: true,
    },
  };
  // Same body shape as the backend's HTTPException handler (flocks/server/app.py).
  const httpError = (status: number, message: string) => Object.assign(
    new Error(`Request failed with status code ${status}`),
    { response: { status, data: { error: 'HTTPException', message } } },
  );
  const forbidden = httpError(403, '仅管理员可执行该操作');

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.useProviders.mockReturnValue({
      providers: [provider],
      connectedIds: [provider.id],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({ data: null });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model], total: 1 } });
    mocks.getModelSettings.mockResolvedValue({ data: { enabled: true } });
    mocks.createDefinition.mockResolvedValue({ data: { id: 'qwen3.8-max' } });
    // Mirror the backend: these endpoints are require_admin.
    mocks.getCredentials.mockRejectedValue(forbidden);
    mocks.revealCredentials.mockRejectedValue(forbidden);
    mocks.testCredentials.mockRejectedValue(forbidden);
  });

  it('lets members test models while every configuration change stays with admins', async () => {
    const user = userEvent.setup();
    mocks.authUser = { role: 'member' };
    mocks.testCredentials.mockResolvedValue({
      data: { success: true, message: 'ok', latency_ms: 12, answer: 'Paris' },
    });
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('deepseek-v4-flash', { selector: 'h4' })).toBeInTheDocument();
    await waitFor(() => {
      expect(mocks.listModelSettings).toHaveBeenCalledWith('threatbook-cn-llm');
    });
    expect(screen.getByText('detail.configAdminOnly')).toBeInTheDocument();
    // Nothing that changes providers, models or the default model.
    expect(screen.queryByTitle('Configure')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add Provider' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'addModel' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'discovery.checkAndFetch' })).not.toBeInTheDocument();
    expect(screen.queryByTitle('status.disabled')).not.toBeInTheDocument();
    expect(screen.queryByTitle('Delete')).not.toBeInTheDocument();
    expect(screen.queryByTitle('dashboard.setDefaultModel')).not.toBeInTheDocument();
    expect(screen.queryByTitle('dashboard.editFallbackModels')).not.toBeInTheDocument();

    await user.click(screen.getByTitle('form.testConnection'));
    await waitFor(() => {
      expect(mocks.testCredentials).toHaveBeenCalledWith('threatbook-cn-llm', 'deepseek-v4-flash');
    });
    expect(await screen.findByText('12ms')).toBeInTheDocument();

    mocks.testCredentials.mockClear();
    await user.click(screen.getByRole('button', { name: /detail\.batchTest/ }));
    await waitFor(() => {
      expect(mocks.testCredentials).toHaveBeenCalledWith('threatbook-cn-llm', 'deepseek-v4-flash');
    });
    expect(mocks.getCredentials).not.toHaveBeenCalled();
    expect(mocks.revealCredentials).not.toHaveBeenCalled();
    expect(mocks.toast.error).not.toHaveBeenCalled();
  });

  it('shows members the model settings read-only', async () => {
    const user = userEvent.setup();
    mocks.authUser = { role: 'member' };
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByText('deepseek-v4-flash', { selector: 'h4' }));
    const sheet = await screen.findByTestId('entity-sheet');
    expect(within(sheet).getByText('detail.configAdminOnly')).toBeInTheDocument();
    expect(within(sheet).getByRole('group')).toBeDisabled();
    // A details view: no save or cancel, the sheet still closes.
    expect(sheet).toHaveAttribute('data-read-only', 'true');
    expect(within(sheet).queryByRole('button', { name: 'Save' })).not.toBeInTheDocument();
    expect(within(sheet).getByRole('button', { name: 'Close sheet' })).toBeInTheDocument();
    expect(mocks.createDefinition).not.toHaveBeenCalled();
    expect(mocks.updateModelSettings).not.toHaveBeenCalled();
  });

  it('leaves an invalid default model for an admin to clear', async () => {
    mocks.authUser = { role: 'member' };
    mocks.getResolved.mockResolvedValue({ data: { provider_id: 'gone', model_id: 'gone-model' } });
    renderWithRouter(<ModelPage />);

    await waitFor(() => expect(mocks.toast.warning).toHaveBeenCalled());
    // Nothing was cleared, so members are not told it was.
    expect(mocks.toast.warning).toHaveBeenCalledWith('dashboard.defaultModelInvalidMember');
    expect(mocks.toast.warning).not.toHaveBeenCalledWith('dashboard.defaultModelInvalid');
    expect(mocks.deleteDefault).not.toHaveBeenCalled();
  });

  it('ignores connection failures cached while member tests were refused', async () => {
    mocks.authUser = { role: 'member' };
    // What the old page stored after a member's batch test came back 403.
    localStorage.setItem('flocks_provider_connection_cache', JSON.stringify({
      'threatbook-cn-llm': { status: 'failed', ts: Date.now() },
    }));
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('deepseek-v4-flash', { selector: 'h4' })).toBeInTheDocument();
    expect(screen.getByText('1 models')).toBeInTheDocument();
    expect(screen.queryByText('status.connectionFailed')).not.toBeInTheDocument();
    expect(localStorage.getItem('flocks_provider_connection_cache')).toBeNull();
  });

  it('still restores connection results cached by an admin test', async () => {
    localStorage.setItem('flocks_provider_connection_cache_v2', JSON.stringify({
      'threatbook-cn-llm': { status: 'failed', ts: Date.now() },
    }));
    mocks.getCredentials.mockResolvedValue({ data: null });
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('status.connectionFailed')).toBeInTheDocument();
  });

  it('tells members to ask an administrator when no provider is configured', async () => {
    mocks.authUser = { role: 'member' };
    mocks.useProviders.mockReturnValue({
      providers: [],
      connectedIds: [],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('providerList.emptyHintMember')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add First Provider' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add Provider' })).not.toBeInTheDocument();
  });

  it('tells members to ask an administrator when a provider has no models', async () => {
    mocks.authUser = { role: 'member' };
    mocks.listDefinitions.mockResolvedValue({ data: { models: [], total: 0 } });
    renderWithRouter(<ModelPage />);

    expect(await screen.findByText('detail.noModelsMember')).toBeInTheDocument();
    expect(screen.queryByText('detail.addModelHint')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'addModel' })).not.toBeInTheDocument();
  });

  it('keeps single-model and batch connection tests for admins', async () => {
    const user = userEvent.setup();
    mocks.getCredentials.mockResolvedValue({ data: null });
    mocks.testCredentials.mockResolvedValue({
      data: { success: true, message: 'ok', latency_ms: 12, answer: 'pong' },
    });
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByTitle('form.testConnection'));
    await waitFor(() => {
      expect(mocks.testCredentials).toHaveBeenCalledWith('threatbook-cn-llm', 'deepseek-v4-flash');
    });
    expect(await screen.findByText('12ms')).toBeInTheDocument();

    mocks.testCredentials.mockClear();
    await user.click(screen.getByRole('button', { name: /detail\.batchTest/ }));
    await waitFor(() => {
      expect(mocks.testCredentials).toHaveBeenCalledWith('threatbook-cn-llm', 'deepseek-v4-flash');
    });
    expect(screen.queryByText('detail.configAdminOnly')).not.toBeInTheDocument();
    expect(screen.getByTitle('Configure')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'addModel' })).toBeInTheDocument();
    expect(screen.getByTitle('status.disabled')).toBeInTheDocument();
    expect(mocks.getCredentials).toHaveBeenCalledWith('threatbook-cn-llm');
  });

  it('shows the backend reason instead of the bare status code when a model test is rejected', async () => {
    const user = userEvent.setup();
    mocks.getCredentials.mockResolvedValue({ data: null });
    mocks.testCredentials.mockRejectedValue(httpError(500, 'upstream exploded'));
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByTitle('form.testConnection'));

    const badge = await screen.findByText('detail.failed', { selector: 'span' });
    expect(badge).toHaveAttribute('title', 'upstream exploded');
  });

  it('shows the backend reason when opening the provider configuration fails', async () => {
    const user = userEvent.setup();
    mocks.getCredentials.mockRejectedValue(httpError(403, '仅管理员可执行该操作'));
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByTitle('Configure'));

    await waitFor(() => {
      expect(mocks.toast.error).toHaveBeenCalledWith('configFailed', '仅管理员可执行该操作');
    });
    expect(screen.queryByTestId('entity-sheet')).not.toBeInTheDocument();
  });
});

describe('ModelPage default model selector', () => {
  const providers = [
    {
      id: 'openai',
      name: 'OpenAI Gateway',
      source: 'config',
      env: [],
      key: null,
      options: {},
      models: {},
      configured: true,
      modelCount: 1,
      category: 'connected',
    },
    {
      id: 'minimax',
      name: 'MiniMax Cloud',
      source: 'config',
      env: [],
      key: null,
      options: {},
      models: {},
      configured: true,
      modelCount: 1,
      category: 'connected',
    },
    {
      id: 'disconnected',
      name: 'Disconnected Provider',
      source: 'config',
      env: [],
      key: null,
      options: {},
      models: {},
      configured: false,
      modelCount: 1,
      category: 'available',
    },
  ];
  const models = [
    {
      id: 'gpt-4o',
      name: 'GPT-4o',
      provider_id: 'openai',
      model_type: 'llm',
      status: 'active',
      capabilities: { features: [], supports_streaming: true, supports_tools: true },
    },
    {
      id: 'minimax-m3',
      name: 'MiniMax Vision M3',
      provider_id: 'minimax',
      model_type: 'llm',
      status: 'active',
      capabilities: {
        features: [],
        supports_streaming: true,
        supports_tools: true,
        supports_vision: false,
        modalities: { input: ['text', 'image'], output: ['text'] },
      },
      limits: { context_window: 200000, max_output_tokens: 8192 },
      pricing: { input: 1.25, output: 5, cache_read: 0.25, unit: 1000000, currency: 'USD' },
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.useProviders.mockReturnValue({
      providers,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({ data: { provider_id: 'openai', model_id: 'gpt-4o' } });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.setFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models, total: models.length } });
    mocks.createDefinition.mockResolvedValue({ data: {} });
    mocks.getModelSettings.mockResolvedValue({
      data: { enabled: true, default_parameters: {} },
    });
    mocks.updateModelSettings.mockResolvedValue({ data: {} });
    mocks.getCredentials.mockResolvedValue({ data: null });
    mocks.testCredentials.mockResolvedValue({ data: { success: true, latency_ms: 10 } });
  });

  it('shows provider groups, model identity, vision, and details', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByTitle('dashboard.setDefaultModel'));
    const heading = await screen.findByRole('heading', { name: 'dashboard.setDefaultModel' });
    const selector = within(heading.parentElement?.parentElement as HTMLElement);

    expect(selector.getByText('MiniMax Cloud')).toBeInTheDocument();
    expect(selector.getByText('MiniMax Vision M3')).toBeInTheDocument();
    expect(selector.getByText('minimax-m3')).toBeInTheDocument();
    expect(selector.getByText('form.vision')).toBeInTheDocument();
    expect(selector.getByRole('button', {
      name: 'modelSelection.info GPT-4o',
    })).toBeInTheDocument();

    await user.click(selector.getByRole('button', {
      name: 'modelSelection.info MiniMax Vision M3',
    }));

    const tooltip = await screen.findByRole('tooltip');
    expect(within(tooltip).getByText('form.modelId')).toBeInTheDocument();
    expect(within(tooltip).getByText('form.contextWindow')).toBeInTheDocument();
    expect(within(tooltip).getByText('form.pricing')).toBeInTheDocument();
    expect(tooltip).toHaveTextContent('minimax-m3');
    expect(tooltip).toHaveTextContent(/200(?:K|,?000)/);
    expect(tooltip).toHaveTextContent(/1\.25/);
    expect(tooltip).toHaveTextContent(/\b5(?:\.0+)?\b/);
    expect(tooltip).toHaveTextContent('$1.25/$5/$0.25/M');
    expect(tooltip).toHaveTextContent(/USD|\$/);
  });

  it('shows and saves cache-read pricing in model details', async () => {
    const user = userEvent.setup();
    mocks.listDefinitions.mockResolvedValue({
      data: {
        models: [
          models[0],
          {
            ...models[1],
            pricing: {
              input: 1,
              output: 2,
              cache_read: 0.2,
              unit: 1000000,
              currency: 'CNY',
            },
          },
        ],
        total: models.length,
      },
    });
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByText('MiniMax Vision M3'));
    const cacheReadLabel = await screen.findByText('form.cacheRead');
    const cacheReadInput = cacheReadLabel.parentElement?.querySelector('input');
    const inputPrice = screen.getByText('form.input').parentElement?.querySelector('input');
    const outputPrice = screen.getByText('form.output').parentElement?.querySelector('input');
    const currencySelect = screen.getByText('form.currency').parentElement?.querySelector('select');
    expect(cacheReadInput).toHaveValue(0.2);

    await user.selectOptions(currencySelect as HTMLSelectElement, 'USD');

    expect(inputPrice).toHaveValue(0.142857);
    expect(outputPrice).toHaveValue(0.285714);
    expect(cacheReadInput).toHaveValue(0.028571);

    await user.selectOptions(currencySelect as HTMLSelectElement, 'CNY');
    expect(inputPrice).toHaveValue(1);
    expect(outputPrice).toHaveValue(2);
    expect(cacheReadInput).toHaveValue(0.2);

    await user.selectOptions(currencySelect as HTMLSelectElement, 'USD');

    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      expect(mocks.createDefinition).toHaveBeenCalledWith(
        'minimax',
        expect.objectContaining({
          input_price: 0.142857,
          output_price: 0.285714,
          cache_read_price: 0.028571,
          currency: 'USD',
        }),
      );
    });
  });

  it('keeps prices unchanged when the source currency is unsupported', async () => {
    const user = userEvent.setup();
    mocks.listDefinitions.mockResolvedValue({
      data: {
        models: [
          models[0],
          {
            ...models[1],
            pricing: {
              input: 1,
              output: 2,
              cache_read: 0.2,
              unit: 1000000,
              currency: 'EUR',
            },
          },
        ],
        total: models.length,
      },
    });
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByText('MiniMax Vision M3'));
    const inputPrice = screen.getByText('form.input').parentElement?.querySelector('input');
    const outputPrice = screen.getByText('form.output').parentElement?.querySelector('input');
    const cacheReadPrice = screen.getByText('form.cacheRead').parentElement?.querySelector('input');
    const currencySelect = screen.getByText('form.currency').parentElement?.querySelector('select');

    expect(currencySelect).toHaveValue('EUR');
    await user.selectOptions(currencySelect as HTMLSelectElement, 'CNY');

    expect(currencySelect).toHaveValue('EUR');
    expect(inputPrice).toHaveValue(1);
    expect(outputPrice).toHaveValue(2);
    expect(cacheReadPrice).toHaveValue(0.2);
  });

  it('sends null when the cache-read price is cleared', async () => {
    const user = userEvent.setup();
    renderWithRouter(<ModelPage />);

    await user.click(await screen.findByText('MiniMax Vision M3'));
    const cacheReadPrice = screen.getByText('form.cacheRead').parentElement?.querySelector('input');
    await user.clear(cacheReadPrice as HTMLInputElement);
    await user.click(screen.getByRole('button', { name: 'Save' }));

    await waitFor(() => {
      expect(mocks.createDefinition).toHaveBeenCalledWith(
        'minimax',
        expect.objectContaining({ cache_read_price: null }),
      );
    });
  });
});

describe('ModelPage auxiliary model editor', () => {
  const providers = [
    {
      id: 'openai',
      name: 'OpenAI Gateway',
      source: 'config',
      env: [],
      key: null,
      options: {},
      models: {},
      configured: true,
      modelCount: 2,
      category: 'connected',
    },
    {
      id: 'minimax',
      name: 'MiniMax Cloud',
      source: 'config',
      env: [],
      key: null,
      options: {},
      models: {},
      configured: true,
      modelCount: 1,
      category: 'connected',
    },
  ];
  const models = [
    {
      id: 'gpt-4o',
      name: 'GPT-4o',
      provider_id: 'openai',
      model_type: 'llm',
      status: 'active',
      capabilities: { features: [], supports_streaming: true, supports_tools: true },
    },
    {
      id: 'unconfigured-model',
      name: 'Unconfigured Model',
      provider_id: 'disconnected',
      model_type: 'llm',
      status: 'active',
      capabilities: { features: [], supports_streaming: true, supports_tools: true },
    },
    {
      id: 'gpt-4o-mini',
      name: 'GPT-4o Mini',
      provider_id: 'openai',
      model_type: 'llm',
      status: 'active',
      capabilities: { features: [], supports_streaming: true, supports_tools: true },
    },
    {
      id: 'minimax-m3',
      name: 'MiniMax M3',
      provider_id: 'minimax',
      model_type: 'llm',
      status: 'active',
      capabilities: { features: [], supports_streaming: true, supports_tools: true },
    },
  ];

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.useProviders.mockReturnValue({
      providers,
      connectedIds: ['openai', 'minimax'],
      loading: false,
      error: null,
      refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({
      data: { provider_id: 'openai', model_id: 'gpt-4o' },
    });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.setFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models, total: models.length } });
    mocks.getCredentials.mockResolvedValue({ data: null });
    mocks.testCredentials.mockResolvedValue({ data: { success: true, latency_ms: 10 } });
  });

  async function openEditor(user: ReturnType<typeof userEvent.setup>) {
    renderWithRouter(<ModelPage />);
    await user.click(await screen.findByTitle('dashboard.editFallbackModels'));
    return screen.findByRole('dialog', { name: 'fallbacks.title' });
  }

  it('explains automatic routing when no auxiliary models are configured', async () => {
    const user = userEvent.setup();
    const dialog = await openEditor(user);

    expect(within(dialog).getByText('fallbacks.empty')).toBeInTheDocument();
    expect(within(dialog).getByText('fallbacks.emptyHint')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'fallbacks.save' })).toBeDisabled();
  });

  it('adds and saves an auxiliary model without offering the primary model', async () => {
    const user = userEvent.setup();
    const dialog = await openEditor(user);
    const editor = within(dialog);

    await user.click(editor.getByRole('button', { name: 'fallbacks.add' }));
    expect(editor.queryByRole('button', { name: /GPT-4o gpt-4o$/ })).not.toBeInTheDocument();
    expect(editor.queryByRole('button', { name: /Unconfigured Model/ })).not.toBeInTheDocument();
    await user.click(editor.getByRole('button', { name: /MiniMax M3 minimax-m3/ }));
    await user.click(editor.getByRole('button', { name: 'fallbacks.save' }));

    await waitFor(() => {
      expect(mocks.setFallbacks).toHaveBeenCalledWith([
        { provider_id: 'minimax', model_id: 'minimax-m3' },
      ]);
    });
  });

  it('reorders configured auxiliary models before saving', async () => {
    mocks.getFallbacks.mockResolvedValue({
      data: {
        fallback_providers: [
          { provider_id: 'minimax', model_id: 'minimax-m3' },
          { provider_id: 'openai', model_id: 'gpt-4o-mini' },
        ],
      },
    });
    const user = userEvent.setup();
    const dialog = await openEditor(user);
    const editor = within(dialog);

    await user.click(editor.getAllByRole('button', { name: 'fallbacks.moveDown' })[0]);
    await user.click(editor.getByRole('button', { name: 'fallbacks.save' }));

    await waitFor(() => {
      expect(mocks.setFallbacks).toHaveBeenCalledWith([
        { provider_id: 'openai', model_id: 'gpt-4o-mini' },
        { provider_id: 'minimax', model_id: 'minimax-m3' },
      ]);
    });
  });

  it('keeps the editor open and reports save failures', async () => {
    mocks.setFallbacks.mockRejectedValueOnce(new Error('configuration is read-only'));
    const user = userEvent.setup();
    const dialog = await openEditor(user);
    const editor = within(dialog);

    await user.click(editor.getByRole('button', { name: 'fallbacks.add' }));
    await user.click(editor.getByRole('button', { name: /MiniMax M3 minimax-m3/ }));
    await user.click(editor.getByRole('button', { name: 'fallbacks.save' }));

    await waitFor(() => {
      expect(mocks.toast.error).toHaveBeenCalledWith(
        'operationFailed',
        'configuration is read-only',
      );
    });
    expect(screen.getByRole('dialog', { name: 'fallbacks.title' })).toBeInTheDocument();
  });

  it('blocks saving stale entries until they are removed, then clears the chain', async () => {
    mocks.getFallbacks.mockResolvedValue({
      data: {
        fallback_providers: [
          { provider_id: 'retired', model_id: 'retired-model' },
        ],
      },
    });
    const user = userEvent.setup();
    const dialog = await openEditor(user);
    const editor = within(dialog);

    expect(editor.getByText('fallbacks.unavailable')).toBeInTheDocument();
    expect(editor.getByText('fallbacks.removeInvalidHint')).toBeInTheDocument();
    expect(editor.getByRole('button', { name: 'fallbacks.save' })).toBeDisabled();

    await user.click(editor.getByRole('button', { name: 'fallbacks.remove' }));
    await user.click(editor.getByRole('button', { name: 'fallbacks.save' }));

    await waitFor(() => expect(mocks.setFallbacks).toHaveBeenCalledWith([]));
  });

  it('blocks edits until a failed configuration load is retried', async () => {
    mocks.getFallbacks
      .mockRejectedValueOnce(new Error('auxiliary request failed'))
      .mockResolvedValueOnce({ data: { fallback_providers: [] } });
    const user = userEvent.setup();
    const dialog = await openEditor(user);
    const editor = within(dialog);

    expect(await editor.findByText('fallbacks.loadFailed')).toBeInTheDocument();
    expect(editor.getByRole('button', { name: 'fallbacks.save' })).toBeDisabled();
    await user.click(editor.getByRole('button', { name: 'fallbacks.retry' }));

    await waitFor(() => expect(mocks.getFallbacks).toHaveBeenCalledTimes(2));
    await waitFor(() => {
      expect(editor.queryByText('fallbacks.loadFailed')).not.toBeInTheDocument();
    });
  });
});

describe('ModelPage reasoning effort (INC-A6754F06)', () => {
  const provider = {
    id: 'openai',
    name: 'OpenAI',
    source: 'config',
    env: [],
    key: null,
    options: {},
    models: {},
    configured: true,
    modelCount: 1,
    category: 'connected',
  };
  const model = {
    id: 'gpt-5.4',
    name: 'gpt-5.4',
    provider_id: 'openai',
    model_type: 'llm',
    status: 'active',
    fetch_from: 'predefined',
    capabilities: { features: ['reasoning'], supports_streaming: true, supports_tools: true, supports_reasoning: true },
  };
  const levels = ['low', 'medium', 'high', 'xhigh'];
  const settings = (defaultParameters: Record<string, unknown>, options: Record<string, unknown> | null) => ({
    data: { enabled: true, default_parameters: defaultParameters, reasoning_effort_options: options },
  });

  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    sessionStorage.clear();
    mocks.useProviders.mockReturnValue({
      providers: [provider], connectedIds: [provider.id], loading: false, error: null, refetch: mocks.refetch,
    });
    mocks.getSummary.mockResolvedValue({ data: null });
    mocks.getResolved.mockResolvedValue({ data: null });
    mocks.getFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.setFallbacks.mockResolvedValue({ data: { fallback_providers: [] } });
    mocks.listDefinitions.mockResolvedValue({ data: { models: [model], total: 1 } });
    mocks.getCredentials.mockResolvedValue({ data: null });
    mocks.createDefinition.mockResolvedValue({ data: { id: model.id } });
    mocks.updateModelSettings.mockResolvedValue({ data: {} });
  });

  async function openSheet(user: ReturnType<typeof userEvent.setup>) {
    renderWithRouter(<ModelPage />);
    await user.click(await screen.findByText('gpt-5.4', { selector: 'h4' }));
    const sheet = await screen.findByTestId('entity-sheet');
    // The sheet (not the list) asks for the reasoning-effort description.
    await waitFor(() => expect(mocks.getModelSettings).toHaveBeenCalledWith('openai', 'gpt-5.4', { reasoning: true }));
    return sheet;
  }
  const savedParameters = () => mocks.updateModelSettings.mock.calls.at(-1)?.[2]?.default_parameters;

  it('offers the levels the model maps, follows the global default until one is chosen, and saves the choice', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, temperature: 0.2 },
      { levels, configured: null, default: 'high', effective: 'high' },
    ));
    const sheet = await openSheet(user);
    const select = await within(sheet).findByLabelText('form.reasoningEffort') as HTMLSelectElement;
    expect(select).toHaveValue('');
    expect(select).toBeEnabled();
    expect([...select.options].map(option => option.value)).toEqual(['', ...levels]);
    expect(within(sheet).getByText('form.reasoningEffortHint')).toBeInTheDocument();

    await user.selectOptions(select, 'low');
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(mocks.updateModelSettings).toHaveBeenCalledWith('openai', 'gpt-5.4', {
      enabled: true,
      default_parameters: { enable_thinking: true, temperature: 0.2, reasoning_effort: 'low' },
    });
  });

  it('going back to the global default removes the model\'s own level and keeps its other parameters', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, reasoning_effort: 'low', temperature: 0.2 },
      { levels, configured: 'low', default: 'high', effective: 'low' },
    ));
    const sheet = await openSheet(user);
    const select = await within(sheet).findByLabelText('form.reasoningEffort') as HTMLSelectElement;
    expect(select).toHaveValue('low');

    await user.selectOptions(select, '');
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toEqual({ enable_thinking: true, temperature: 0.2 });
  });

  it('keeps a level set by hand that the model lacks, and says what requests use instead', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, reasoning_effort: 'minimal' },
      { levels, configured: 'minimal', default: 'high', effective: 'low' },
    ));
    const sheet = await openSheet(user);
    const select = await within(sheet).findByLabelText('form.reasoningEffort') as HTMLSelectElement;
    expect(select).toHaveValue('minimal');
    expect(within(select).getByRole('option', { name: 'form.reasoningEffortUnsupported' })).toBeInTheDocument();
  });

  it('stays choosable while reasoning is off, and says whether this model still sends the level', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: false },
      { levels, configured: null, default: 'high', effective: 'high', applies_when_off: false },
    ));
    const sheet = await openSheet(user);
    const select = await within(sheet).findByLabelText('form.reasoningEffort');
    expect(select).toBeEnabled();
    expect(within(sheet).getByText('form.reasoningEffortOff')).toBeInTheDocument();
    cleanup();

    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: false },
      { levels, configured: null, default: 'high', effective: 'high', applies_when_off: true },
    ));
    const always = await openSheet(user);
    expect(await within(always).findByText('form.reasoningEffortOffStillApplies')).toBeInTheDocument();
    expect(within(always).queryByText('form.reasoningEffortOff')).not.toBeInTheDocument();
  });

  it('reads an on/off word in enable_thinking the way requests do', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: 'false', reasoning_effort: 'low' },
      { levels, configured: 'low', default: 'high', effective: 'low' },
    ));
    const sheet = await openSheet(user);
    await within(sheet).findByLabelText('form.reasoningEffort');
    const toggle = within(sheet).getByRole('switch', { name: 'form.reasoning' });
    expect(toggle).toHaveAttribute('aria-checked', 'false');
    expect(within(sheet).getByText('form.reasoningEffortOff')).toBeInTheDocument();
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toBeUndefined();
  });

  it('saves the configuration as it was when the level was not touched', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, reasoning_effort: null },
      { levels, configured: null, default: 'high', effective: 'high' },
    ));
    const sheet = await openSheet(user);
    await within(sheet).findByLabelText('form.reasoningEffort');
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    // Nothing about reasoning changed: the stored parameters (null included) are not sent back.
    expect(savedParameters()).toBeUndefined();

    // Switching reasoning sends the parameters, with the untouched level as stored.
    cleanup();
    mocks.updateModelSettings.mockClear();
    const again = await openSheet(user);
    await within(again).findByLabelText('form.reasoningEffort');
    await user.click(within(again).getByRole('switch', { name: 'form.reasoning' }));
    await user.click(within(again).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toEqual({ enable_thinking: false, reasoning_effort: null });
  });

  it('saving only another field does not send back parameters another window may have changed', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, reasoning_effort: 'low' },
      { levels, configured: 'low', default: 'high', effective: 'low' },
    ));
    const sheet = await openSheet(user);
    await within(sheet).findByLabelText('form.reasoningEffort');
    const name = within(sheet).getAllByDisplayValue('gpt-5.4').find(input => !input.hasAttribute('readonly'))!;
    await user.clear(name);
    await user.type(name, 'GPT 5.4 renamed');
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toBeUndefined();
    expect(mocks.createDefinition).toHaveBeenCalledWith('openai', expect.objectContaining({ name: 'GPT 5.4 renamed' }));

    // Switching reasoning is a parameter change: it is sent, with the stored level kept.
    cleanup();
    mocks.updateModelSettings.mockClear();
    const again = await openSheet(user);
    await within(again).findByLabelText('form.reasoningEffort');
    await user.click(within(again).getByRole('switch', { name: 'form.reasoning' }));
    await user.click(within(again).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toEqual({ enable_thinking: false, reasoning_effort: 'low' });
  });

  it("shows a level the model's extra_body fixes as read-only, and saving leaves it alone", async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, reasoning_effort: 'low', extra_body: { reasoning_effort: 'max' } },
      { levels, configured: 'low', default: 'high', effective: null, pinned_by_extra_body: true, extra_body_effort: 'max' },
    ));
    const sheet = await openSheet(user);
    expect(await within(sheet).findByText('form.reasoningEffortPinned:reasoningLevels.max')).toBeInTheDocument();
    expect(within(sheet).queryByRole('combobox', { name: 'form.reasoningEffort' })).not.toBeInTheDocument();
    await user.click(within(sheet).getByRole('switch', { name: 'form.reasoning' }));
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toEqual({ enable_thinking: false, reasoning_effort: 'low', extra_body: { reasoning_effort: 'max' } });
    cleanup();

    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, extra_body: { reasoning_effort: null } },
      { levels, configured: null, default: 'high', effective: null, pinned_by_extra_body: true, extra_body_effort: null },
    ));
    const empty = await openSheet(user);
    expect(await within(empty).findByText('form.reasoningEffortPinnedEmpty')).toBeInTheDocument();
    cleanup();

    // A value written by hand is shown as requests send it, not as the level it resembles.
    mocks.getModelSettings.mockResolvedValue(settings(
      { enable_thinking: true, extra_body: { reasoning_effort: ' MAX ' } },
      { levels, configured: null, default: 'high', effective: null, pinned_by_extra_body: true, extra_body_effort: ' MAX ' },
    ));
    const raw = await openSheet(user);
    expect(await within(raw).findByText('form.reasoningEffortPinned: MAX')).toBeInTheDocument();
  });

  it('shows nothing for a model without a choice, and saving the switch keeps a level set by hand', async () => {
    const user = userEvent.setup();
    mocks.getModelSettings.mockResolvedValue(settings({ enable_thinking: true, reasoning_effort: 'max' }, null));
    const sheet = await openSheet(user);
    expect(within(sheet).queryByText('form.reasoningEffort')).not.toBeInTheDocument();
    expect(within(sheet).queryByRole('combobox', { name: 'form.reasoningEffort' })).not.toBeInTheDocument();
    await user.click(within(sheet).getByRole('switch', { name: 'form.reasoning' }));
    await user.click(within(sheet).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(mocks.updateModelSettings).toHaveBeenCalledTimes(1));
    expect(savedParameters()).toEqual({ enable_thinking: false, reasoning_effort: 'max' });
  });
});
