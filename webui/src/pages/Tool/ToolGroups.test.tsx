import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createInstance } from 'i18next';
import { I18nextProvider, initReactI18next } from 'react-i18next';
import ToolPage from './index';
import { __resetToolsResourceForTesting } from '@/hooks/useTools';
import type { Tool } from '@/api/tool';
import zhTool from '@/locales/zh-CN/tool.json';
import enTool from '@/locales/en-US/tool.json';
import zhGroups from '@/locales/zh-CN/pluginGroups.json';
import enGroups from '@/locales/en-US/pluginGroups.json';
import { pluginGroupsFake } from '@/test/mocks/pluginGroups';

const mocks = vi.hoisted(() => ({
  listPage: vi.fn(), get: vi.fn(), patch: vi.fn(), refresh: vi.fn(), listServices: vi.fn(), listMcp: vi.fn(),
  auth: { role: 'admin' }, toastWarning: vi.fn(), updateService: vi.fn(), deleteService: vi.fn(),
}));
vi.mock('@/api/client', () => ({ default: {
  get: (url: string, config?: { params?: Record<string, unknown> }) => {
    if (url === '/api/tools/page') return mocks.listPage(config?.params);
    if (url === '/api/mcp') return mocks.listMcp();
    if (url.endsWith('/fixtures')) return Promise.resolve({ data: [] });
    return mocks.get(url);
  },
  patch: (...args: unknown[]) => mocks.patch(...args),
  post: (...args: unknown[]) => mocks.refresh(...args),
} }));
vi.mock('@/api/pluginGroups', async (importOriginal) => {
  const { pluginGroupsFake } = await import('@/test/mocks/pluginGroups');
  return { ...(await importOriginal<typeof import('@/api/pluginGroups')>()), pluginGroupAPI: pluginGroupsFake.api };
});
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ user: mocks.auth }) }));
vi.mock('@/api/provider', () => ({ providerAPI: { listApiServices: mocks.listServices, updateApiService: mocks.updateService, deleteApiService: mocks.deleteService } }));
vi.mock('@/components/common/Toast', async (importOriginal) => ({
  // Keep the module's other exports (GroupNav uses useOptionalToast).
  ...(await importOriginal<typeof import('@/components/common/Toast')>()),
  useToast: () => ({ error: vi.fn(), warning: mocks.toastWarning, success: vi.fn() }),
}));

let inventory: Tool[];
const nativeRow = (name: string) => (
  screen.queryByTestId(`tool-card-${name}`)
  ?? screen.queryByTestId(`local-tool-card-${name}`)
  ?? screen.getByRole('button', { name: new RegExp(`^${name}(?: |$)`) }).closest('[draggable]')
) as HTMLElement;
const toolNavNames = () => Array.from(screen.getByRole('complementary', { name: '分组' }).querySelectorAll('button[aria-pressed]'))
  .map((button) => button.getAttribute('title')).filter((title) => title !== '全部' && title !== '未分组');
// The list row's visible fields (name, category, source, provider, status); cards must keep each one.
const rowFields = (row: HTMLElement) => [
  ...Array.from(row.children[1].children).map((cell) => cell.textContent ?? ''),
  ...Array.from(row.children).slice(2, 5).map((cell) => cell.textContent ?? ''),
].filter(Boolean);

async function mount(language = 'zh-CN') {
  const i18n = createInstance();
  await i18n.use(initReactI18next).init({
    lng: language,
    resources: {
      'zh-CN': { tool: zhTool, pluginGroups: zhGroups },
      'en-US': { tool: enTool, pluginGroups: enGroups },
    },
    interpolation: { escapeValue: false },
  });
  const result = render(<I18nextProvider i18n={i18n}><ToolPage /></I18nextProvider>);
  await screen.findByRole('button', { name: 'tool_00' });
  return result;
}

beforeEach(() => {
  vi.clearAllMocks();
  window.localStorage.clear();
  __resetToolsResourceForTesting();
  pluginGroupsFake.reset();
  mocks.auth.role = 'admin';
  vi.spyOn(window, 'confirm').mockReturnValue(true);
  inventory = Array.from({ length: 61 }, (_, index) => ({
    name: `tool_${String(index).padStart(2, '0')}`,
    description: `Complete description ${index}`,
    category: index % 2 ? 'file' : 'custom',
    source: 'plugin_py', source_name: 'Native provider', enabled: true,
    parameters: [], requires_confirmation: false,
    group: index < 30 ? 'Alpha' : index < 60 ? 'Beta' : null,
  }));
  mocks.listServices.mockResolvedValue({ data: [] });
  mocks.listMcp.mockResolvedValue({ data: {} });
  mocks.get.mockImplementation(async (url: string) => ({ data: inventory.find((tool) => url === `/api/tools/${tool.name}`) }));
  mocks.listPage.mockImplementation(async (params: Record<string, any>) => {
    const eligible = inventory.filter((tool) => (!params.q || tool.name.includes(params.q))
      && (!params.source || params.source.split(',').includes(tool.source))
      && (!params.category || params.category.split(',').includes(tool.category))
      && (!params.enabled || params.enabled.split(',').includes(String(tool.enabled))));
    const group: Record<string, number> = {};
    eligible.forEach((tool) => { const name = tool.group?.trim() || ''; group[name] = (group[name] ?? 0) + 1; });
    const selected = eligible.filter((tool) => params.group === undefined || (tool.group?.trim() || '') === params.group);
    return { data: {
      items: selected.slice(params.offset ?? 0, (params.offset ?? 0) + (params.limit ?? 25)),
      total: selected.length, offset: params.offset ?? 0, limit: params.limit ?? 25,
      facets: { group, category: { custom: 31, file: 30 }, source: { plugin_py: selected.length }, source_groups: {}, source_name: { 'Native provider': selected.length }, enabled: { true: selected.length } },
    } };
  });
  mocks.patch.mockImplementation(async (url: string, request: { group: string | null }) => {
    const item = inventory.find((tool) => url === `/api/tools/${encodeURIComponent(tool.name)}`)!;
    item.group = request.group;
    return { data: item };
  });
});

describe('Tools native group attributes and original view preservation', () => {
  it.each([
    ['zh-CN', ['工具名称', '来源', '供应商', '状态', '操作'], '管理'],
    ['en-US', ['Tool Name', 'Source', 'Provider', 'Status', 'Actions'], 'Manage'],
  ] as const)('keeps all native list columns, grids and actions in %s', async (language, labels, manage) => {
    await mount(language);
    const header = screen.getByText(labels[0]).parentElement!;
    expect(Array.from(header.children).map((cell) => cell.textContent)).toEqual(['', ...labels]);
    expect(header.style.gridTemplateColumns).toBe('32px minmax(220px, 3fr) minmax(80px, 1fr) minmax(140px, 1.6fr) minmax(80px, 1fr) minmax(90px, 1fr)');
    const row = nativeRow('tool_00');
    expect(row.children).toHaveLength(6);
    expect(row.style.gridTemplateColumns).toBe(header.style.gridTemplateColumns);
    expect(within(row).getByText('Native provider')).toBeInTheDocument();
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
    expect(screen.getAllByText('Alpha')).toHaveLength(1);
    fireEvent.click(within(row).getByRole('button', { name: manage }));
    await waitFor(() => expect(mocks.get).toHaveBeenCalledWith('/api/tools/tool_00'));
    expect(await screen.findByText('Complete description 0')).toBeInTheDocument();
  });

  it('uses full facets, scalar group filters, distinct All/Ungrouped cache keys and offset zero', async () => {
    await mount();
    const nav = screen.getByRole('complementary', { name: '分组' });
    expect(within(nav).getByRole('button', { name: '全部 61' })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '未分组 1' })).toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_' } });
    await waitFor(() => expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'tool_' })));
    fireEvent.click(screen.getByRole('button', { name: '2' }));
    await screen.findByRole('button', { name: 'tool_25' });
    fireEvent.click(screen.getByRole('button', { name: 'Beta 30' }));
    await screen.findByRole('button', { name: 'tool_30' });
    const betaCalls = mocks.listPage.mock.calls.filter(([params]) => params.group === 'Beta');
    expect(betaCalls).toHaveLength(1);
    expect(betaCalls[0][0]).toEqual(expect.objectContaining({ group: 'Beta', offset: 0, q: 'tool_', sort_by: 'source', sort_dir: 'asc' }));
    fireEvent.click(screen.getByRole('button', { name: '2' }));
    await screen.findByRole('button', { name: 'tool_55' });
    const fields = rowFields(nativeRow('tool_55'));
    expect(fields).toEqual(expect.arrayContaining(['tool_55', 'Native provider', zhTool.enabledBadge.enabled]));
    const requests = mocks.listPage.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: '卡片视图' }));
    const card = nativeRow('tool_55');
    expect(card).toHaveAttribute('data-testid', 'tool-card-tool_55');
    fields.forEach((field) => expect(card.textContent).toContain(field));
    expect(within(card).getByText('Complete description 55')).toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenCalledTimes(requests);
    fireEvent.click(screen.getByRole('button', { name: '全部 61' }));
    await screen.findByTestId('tool-card-tool_00');
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: undefined, offset: 0, q: 'tool_' }));
    fireEvent.click(screen.getByRole('button', { name: '未分组 1' }));
    await screen.findByTestId('tool-card-tool_60');
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: '', offset: 0, q: 'tool_' }));
  });

  it.each(['tool_30', 'no-matching-tools'])('retains Alpha when search facets only show Beta or none (%s)', async (query) => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: query } });
    const selected = await screen.findByRole('button', { name: 'Alpha 0' });
    expect(selected).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: 'tool_30' })).not.toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Alpha', q: query }));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: '' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    expect(await screen.findByRole('button', { name: 'tool_00' })).toBeInTheDocument();
  });

  it('retains Alpha when a column filter only matches Beta', async () => {
    inventory.forEach((tool) => { tool.enabled = tool.group !== 'Alpha'; });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    const header = screen.getByRole('button', { name: '状态' }).parentElement!;
    fireEvent.click(within(header).getAllByRole('button')[1]);
    fireEvent.click(screen.getByRole('checkbox', { name: zhTool.table.enabledLabel }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 0' })).toHaveAttribute('aria-pressed', 'true'));
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Alpha', enabled: 'true' }));
  });

  it('retains the selected group across Local category and zero-match query filters', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: /^本地工具/ }));
    await screen.findByRole('button', { name: /^tool_00 / });
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    fireEvent.click(screen.getByRole('button', { name: `${zhTool.category.file} (12)` }));
    expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('button', { name: /^tool_00 / })).not.toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_30' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 0' })).toHaveAttribute('aria-pressed', 'true'));
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Alpha', q: 'tool_30' }));
  });

  it('preserves a selected group after its first page request fails and retries that group', async () => {
    await mount();
    const originalPage = mocks.listPage.getMockImplementation()!;
    mocks.listPage.mockImplementation((params) => params.group === 'Beta' ? Promise.reject(new Error('group page offline')) : originalPage(params));
    fireEvent.click(screen.getByRole('button', { name: 'Beta 30' }));
    await screen.findByText('group page offline');
    expect(screen.queryByRole('button', { name: 'tool_00' })).not.toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Beta' }));
    mocks.listPage.mockImplementation(originalPage);
    mocks.refresh.mockResolvedValue({ data: { status: 'success', tool_count: inventory.length, message: '', stages: {}, errors: [] } });
    fireEvent.click(screen.getByTitle(zhTool.button.refreshList));
    await screen.findByRole('button', { name: 'tool_30' });
    expect(screen.getByRole('button', { name: 'Beta 30' })).toHaveAttribute('aria-pressed', 'true');
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Beta', offset: 0 }));
  });

  it('creates a group only after query-independent name validation with a single-field native save', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: '新建分组' }));
    fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'New native group' } });
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'tool_00' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: 'New native group' }));
    await screen.findByRole('button', { name: 'New native group 1' });
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ limit: 1, offset: 0, q: undefined }));
    expect(mocks.refresh).not.toHaveBeenCalled();
  });

  it.each(['create', 'rename'])('rejects %s collisions outside filtered facets before any native writes', async (operation) => {
    await mount();
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_00' } });
    await waitFor(() => expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'tool_00' })));
    await screen.findByRole('button', { name: 'Alpha 1' });
    expect(screen.queryByRole('button', { name: 'Beta 30' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: operation === 'create' ? '新建分组' : '重命名分组 Alpha' }));
    fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'Beta' } });
    if (operation === 'create') fireEvent.change(screen.getByRole('combobox'), { target: { value: 'tool_00' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(zhGroups.validation.duplicate));
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ limit: 1, offset: 0, q: undefined, source: undefined, group: undefined }));
    expect(mocks.patch).not.toHaveBeenCalled();
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it.each(['api', 'mcp'])('keeps the native %s group selected while a child-tool search loads', async (tab) => {
    mocks.listServices.mockResolvedValue({ data: [
      { id: 'native-a', name: 'Native service A', group: 'Services', enabled: true, status: 'connected', tool_count: 0 },
      { id: 'native-b', name: 'Native service B', group: null, enabled: true, status: 'connected', tool_count: 0 },
    ] });
    mocks.listMcp.mockResolvedValue({ data: {
      'native-a': { status: 'connected', group: 'Services', tools: [], resources: [] },
      'native-b': { status: 'connected', group: null, tools: [], resources: [] },
    } });
    const originalGet = mocks.get.getMockImplementation()!;
    mocks.get.mockImplementation((url: string) => {
      if (url.startsWith('/api/mcp/catalog/')) return Promise.resolve({ data: url.endsWith('/categories') ? {} : [] });
      return originalGet(url);
    });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: tab === 'api' ? /^API 集成/ : /^MCP 服务/ }));
    const groupButton = await screen.findByRole('button', { name: 'Services 1' });
    fireEvent.click(groupButton);
    await waitFor(() => expect(screen.getByRole('button', { name: 'Services 1' })).toHaveAttribute('aria-pressed', 'true'));
    const originalPage = mocks.listPage.getMockImplementation()!;
    let resolvePage!: (result: unknown) => void;
    mocks.listPage.mockImplementation((params) => params.q ? new Promise((resolve) => { resolvePage = resolve; }) : originalPage(params));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'native' } });
    await waitFor(() => expect(resolvePage).toBeDefined());
    expect(screen.getByRole('button', { name: 'Services 1' })).toBe(groupButton);
    expect(groupButton).toHaveAttribute('aria-pressed', 'true');
    resolvePage(await originalPage({ q: 'native', source: tab, offset: 0, limit: 25 }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Services 1' })).toHaveAttribute('aria-pressed', 'true'));
    expect(screen.queryByText(tab === 'api' ? 'Native service B' : 'native-b')).not.toBeInTheDocument();
  });

  it('counts all ten API services, excludes devices, and stays synchronized after native changes', async () => {
    let services = Array.from({ length: 26 }, (_, index) => ({
      id: `api-${index}`, name: `API service ${index}`, enabled: index < 7 || index >= 10,
      integration_type: index >= 10 ? 'device' : undefined, group: index < 5 ? 'Ops' : null,
      status: 'unknown', tool_count: 0, builtin: false, verify_ssl: false,
    }));
    mocks.listServices.mockImplementation(async () => ({ data: services }));
    mocks.updateService.mockImplementation(async (id, body) => {
      services = services.map((service) => service.id === id ? { ...service, ...body } : service);
      return { data: services.find((service) => service.id === id) };
    });
    mocks.deleteService.mockImplementation(async (id) => {
      services = services.filter((service) => service.id !== id);
      return { data: {} };
    });
    mocks.refresh.mockResolvedValue({ data: { status: 'success', tool_count: 61, message: '', stages: {}, errors: [] } });
    await mount();
    fireEvent.click(await screen.findByRole('button', { name: /^API 集成\s+10$/ }));
    await screen.findByText('API service 9');
    const nav = screen.getByRole('complementary');
    expect(within(nav).getByRole('button', { name: '全部 10' })).toBeInTheDocument();
    expect(screen.queryByText('API service 10')).not.toBeInTheDocument();
    const row = (index: number) => screen.getByText(`API service ${index}`).closest('[draggable]') as HTMLElement;
    fireEvent.click(within(row(0)).getByTitle(zhTool.detail.disableServer));
    await waitFor(() => expect(mocks.updateService).toHaveBeenCalledWith('api-0', { enabled: false }));
    await waitFor(() => expect(within(row(0)).getByRole('button', { name: zhTool.detail.enableServer })).toBeEnabled());
    expect(screen.getByRole('button', { name: /^API 集成\s+10$/ })).toBeInTheDocument();
    fireEvent.click(within(row(7)).getByRole('button', { name: zhTool.detail.enableServer }));
    await waitFor(() => expect(mocks.updateService).toHaveBeenCalledWith('api-7', { enabled: true }));
    await waitFor(() => expect(within(row(7)).getByTitle(zhTool.detail.disableServer)).toBeEnabled());
    expect(screen.getByRole('button', { name: /^API 集成\s+10$/ })).toBeInTheDocument();
    fireEvent.click(within(row(9)).getByTitle(zhTool.button.delete));
    await waitFor(() => expect(screen.getByRole('button', { name: /^API 集成\s+9$/ })).toBeInTheDocument());
    await waitFor(() => expect(within(nav).getByRole('button', { name: '全部 9' })).toBeInTheDocument());
    services.push({ ...services[0], id: 'added', name: 'Added API' });
    fireEvent.click(screen.getByTitle(zhTool.button.refreshList));
    await screen.findByText('Added API');
    expect(screen.getByRole('button', { name: /^API 集成\s+10$/ })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '全部 10' })).toBeInTheDocument();
    fireEvent.click(within(nav).getByRole('button', { name: 'Ops 6' }));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'zz-no-match-counts' } });
    await screen.findByText(zhTool.api.noTools);
    expect(screen.getByRole('button', { name: /^API 集成\s+10$/ })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '全部 10' })).toBeInTheDocument();
  });

  it('counts eleven MCP services including zero-tool and inactive rows, without changing tool totals', async () => {
    const statuses = ['connected', 'connected', 'connected', 'connected', 'connected', 'connected', 'connected', 'error', 'disabled', 'disabled', 'disconnected'];
    let servers = Object.fromEntries(statuses.map((status, index) => [index === 6 ? 'gridinsoft' : `mcp-${index}`, {
      status, tools_count: index < 6 ? [6, 6, 6, 1, 15, 15][index] : 0, tools: [], resources: [], group: 'MCP group',
    }]));
    const catalog = Object.keys(servers).filter((id) => id !== 'mcp-10').map((id) => ({
      id, name: id === 'gridinsoft' ? 'GridinSoft' : id, description: 'Native catalog', category: 'intel', tool_type: 'mcp',
      github: '', language: 'python', license: 'MIT', stars: 0, transport: 'stdio', install: {}, env_vars: {},
      system_deps: [], tags: [], official: false, requires_auth: false, group: 'MCP group',
    }));
    mocks.listMcp.mockImplementation(async () => ({ data: servers }));
    mocks.get.mockImplementation(async (url) => ({ data: url.endsWith('/entries') ? catalog : url.endsWith('/categories') ? {} : [] }));
    const originalPage = mocks.listPage.getMockImplementation()!;
    mocks.listPage.mockImplementation((params) => params.source === 'mcp' ? Promise.resolve({ data: {
      items: [], total: params.q ? 0 : 49, offset: 0, limit: 25,
      facets: { group: {}, category: {}, source: { mcp: params.q ? 0 : 49 }, source_groups: { mcp: params.q ? 0 : 6 }, source_name: {}, enabled: { true: 46, false: 3 } },
    } }) : originalPage(params));
    mocks.refresh.mockResolvedValue({ data: { status: 'success', tool_count: 49, message: '', stages: {}, errors: [] } });
    await mount();
    fireEvent.click(await screen.findByRole('button', { name: /^MCP 服务\s+11$/ }));
    await screen.findByText('GridinSoft');
    const nav = screen.getByRole('complementary');
    expect(within(nav).getByRole('button', { name: '全部 11' })).toBeInTheDocument();
    const header = screen.getByRole('heading', { name: zhTool.pageTitle }).parentElement!;
    expect(header).toHaveTextContent(`46 ${zhTool.statusBadge.active}`);
    expect(header).toHaveTextContent(`3 ${zhTool.statusBadge.inactive}`);
    fireEvent.click(within(nav).getByRole('button', { name: 'MCP group 11' }));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'GridinSoft' } });
    await waitFor(() => expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ q: 'GridinSoft' })));
    expect(screen.getByRole('button', { name: /^MCP 服务\s+11$/ })).toBeInTheDocument();
    // A removed catalog-backed configuration still has its original catalog row.
    delete servers['mcp-9'];
    fireEvent.click(screen.getByTitle(zhTool.button.refreshList));
    await waitFor(() => expect(screen.getByTitle(zhTool.button.refreshDone)).toBeEnabled());
    expect(screen.getByRole('button', { name: /^MCP 服务\s+11$/ })).toBeInTheDocument();
    delete servers['mcp-10'];
    fireEvent.click(screen.getByTitle(zhTool.button.refreshDone));
    await waitFor(() => expect(screen.getByRole('button', { name: /^MCP 服务\s+10$/ })).toBeInTheDocument());
    await waitFor(() => expect(within(nav).getByRole('button', { name: '全部 10' })).toBeInTheDocument());
    mocks.listMcp.mockRejectedValue(new Error('native inventory offline'));
    await waitFor(() => expect(screen.getByTitle(zhTool.button.refreshDone)).toBeEnabled());
    fireEvent.click(screen.getByTitle(zhTool.button.refreshDone));
    await screen.findByText('native inventory offline');
    expect(screen.getByRole('button', { name: /^MCP 服务\s+10$/ })).toBeInTheDocument();
    expect(within(nav).getByRole('button', { name: '全部 10' })).toBeInTheDocument();
  });

  it('filters API service names with no child tools and keeps the business group when search is cleared', async () => {
    mocks.listServices.mockResolvedValue({ data: [
      { id: 'qa-alpha', name: 'QA Alpha', description: 'PR765 Alpha fixture', group: 'E2E', enabled: false, tool_count: 0 },
      { id: 'qa-beta', name: 'QA Beta', description: 'PR765 Beta fixture', group: 'E2E', enabled: false, tool_count: 0 },
      { id: 'other-alpha', name: 'Other Alpha', group: 'Other', enabled: false, tool_count: 0 },
    ] });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: /^API 集成/ }));
    await screen.findByText('QA Beta');
    fireEvent.click(screen.getByRole('button', { name: 'E2E 2' }));
    const search = screen.getByPlaceholderText(zhTool.search.placeholder);
    fireEvent.change(search, { target: { value: 'Alpha' } });
    expect(screen.getByText('QA Alpha')).toBeInTheDocument();
    expect(screen.queryByText('QA Beta')).not.toBeInTheDocument();
    expect(screen.queryByText('Other Alpha')).not.toBeInTheDocument();
    await waitFor(() => expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'api', q: 'Alpha' })));
    fireEvent.change(search, { target: { value: 'zz-no-match-765' } });
    expect(await screen.findByText(zhTool.api.noTools)).toBeInTheDocument();
    expect(screen.queryByText('QA Alpha')).not.toBeInTheDocument();
    expect(screen.queryByText('QA Beta')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'E2E 2' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.change(search, { target: { value: '' } });
    expect(screen.getByText('QA Alpha')).toBeInTheDocument();
    expect(screen.getByText('QA Beta')).toBeInTheDocument();
    expect(screen.queryByText('Other Alpha')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'E2E 2' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('matches API child keywords through complete service facets beyond the first 25 tools', async () => {
    mocks.listServices.mockResolvedValue({ data: [
      { id: 'alpha_v1', name: 'QA Alpha', group: 'Services', enabled: true, tool_count: 25 },
      { id: 'beta_v2', name: 'QA Beta', group: 'Services', enabled: true, tool_count: 1 },
      { id: 'gamma_v1', name: 'QA Gamma', group: 'Services', enabled: true, tool_count: 0 },
    ] });
    const toolRows = Array.from({ length: 26 }, (_, index) => ({ ...inventory[0],
      name: `child_${index}`, description: 'needle keyword', source: 'api' as const,
      source_name: index < 25 ? 'alpha_v1' : 'beta_v2' }));
    const apiPage = (params: Record<string, any>) => {
      const matches = toolRows.filter((tool) => !params.q || `${tool.name} ${tool.description} ${tool.source_name}`.toLowerCase().includes(params.q.toLowerCase()));
      const sourceNames: Record<string, number> = {};
      matches.forEach((tool) => { sourceNames[tool.source_name] = (sourceNames[tool.source_name] ?? 0) + 1; });
      return { data: { items: matches.slice(0, 25), total: matches.length, offset: 0, limit: 25,
        facets: { group: {}, category: {}, source: { api: matches.length }, source_groups: { api: Object.keys(sourceNames).length }, source_name: sourceNames, enabled: {} } } };
    };
    const originalPage = mocks.listPage.getMockImplementation()!;
    let resolveSearch!: (result: ReturnType<typeof apiPage>) => void;
    mocks.listPage.mockImplementation((params) => {
      if (params.source !== 'api') return originalPage(params);
      if (params.q === 'needle') return new Promise((resolve) => { resolveSearch = resolve; });
      return Promise.resolve(apiPage(params));
    });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: /^API 集成/ }));
    await screen.findByText('QA Beta');
    const search = screen.getByPlaceholderText(zhTool.search.placeholder);
    fireEvent.change(search, { target: { value: 'needle' } });
    // The old unfiltered facets must not leak into the debounce/loading window.
    expect(screen.queryByText('QA Alpha')).not.toBeInTheDocument();
    expect(screen.queryByText('QA Beta')).not.toBeInTheDocument();
    expect(screen.queryByText(zhTool.api.noTools)).not.toBeInTheDocument();
    await waitFor(() => expect(resolveSearch).toBeDefined());
    expect(screen.getByRole('complementary').parentElement).toHaveAttribute('aria-busy', 'true');
    resolveSearch(apiPage({ q: 'needle' }));
    expect(await screen.findByText('QA Alpha')).toBeInTheDocument();
    expect(screen.getByText('QA Beta')).toBeInTheDocument();
    expect(screen.queryByText('QA Gamma')).not.toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ source: 'api', q: 'needle', offset: 0, limit: 25 }));
    expect(mocks.get).not.toHaveBeenCalled();
    fireEvent.change(search, { target: { value: 'zz-no-match-765' } });
    expect(screen.queryByText('QA Alpha')).not.toBeInTheDocument();
    expect(screen.queryByText('QA Beta')).not.toBeInTheDocument();
    expect(await screen.findByText(zhTool.api.noTools)).toBeInTheDocument();
  });

  it.each([
    ['all', 'list'], ['all', 'cards'], ['local', 'list'], ['local', 'cards'],
  ])('offers an explicit group action in the %s tab %s view without opening tool details', async (tab, viewMode) => {
    await mount();
    if (tab === 'local') {
      fireEvent.click(screen.getByRole('button', { name: /^本地工具/ }));
      await screen.findByRole('button', { name: /^tool_00 / });
    }
    if (viewMode === 'cards') fireEvent.click(screen.getByRole('button', { name: '卡片视图' }));
    const action = within(nativeRow('tool_00')).getByRole('button', { name: zhGroups.editGroup });
    expect(action).toBeEnabled();
    fireEvent.click(action);
    expect(screen.getByRole('combobox')).toHaveValue('Alpha');
    expect(mocks.get).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Beta' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: 'Beta' }));
    expect(mocks.get).toHaveBeenCalledTimes(1);
    expect(mocks.refresh).not.toHaveBeenCalled();
  });

  it('moves one native row with the keyboard equivalent and only reloads metadata', async () => {
    await mount();
    fireEvent.keyDown(nativeRow('tool_00'), { key: 'm', altKey: true });
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Beta' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: 'Beta' }));
    await screen.findByRole('button', { name: 'Beta 31' });
    expect(mocks.refresh).not.toHaveBeenCalled();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('loads every matching native page before confirming and renaming, not just 25 rows', async () => {
    inventory = Array.from({ length: 205 }, (_, index) => ({ ...inventory[0], name: `tool_${String(index).padStart(2, '0')}`, group: 'Alpha' }));
    await mount();
    fireEvent.click(screen.getByRole('button', { name: '重命名分组 Alpha' }));
    fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'Renamed' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledTimes(205));
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: 'Alpha', offset: 0, limit: 200 }));
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: 'Alpha', offset: 200, limit: 200 }));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('205'));
    expect(window.confirm).toHaveBeenCalledWith(expect.stringContaining('tool_204'));
    expect(mocks.patch).toHaveBeenLastCalledWith('/api/tools/tool_204', { group: 'Renamed' });
    expect(mocks.refresh).not.toHaveBeenCalled();
  });

  it('locks shipped rows even when their source is not builtin, while custom members remain movable', async () => {
    inventory[0].group_readonly = true;
    inventory[1].group_readonly = false;
    await mount();
    const dataTransfer = { setData: vi.fn() };
    expect(fireEvent.dragStart(nativeRow('tool_00'), { dataTransfer })).toBe(false);
    expect(dataTransfer.setData).not.toHaveBeenCalled();
    fireEvent.click(within(nativeRow('tool_00')).getByRole('button', { name: zhGroups.editGroup }));
    expect(mocks.toastWarning).toHaveBeenCalledTimes(2);
    expect(mocks.toastWarning).toHaveBeenLastCalledWith('内置工具的分组不能修改。');
    expect(mocks.get).not.toHaveBeenCalled();
    expect(mocks.patch).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: '重命名分组 Alpha' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '删除分组 Alpha' })).toBeDisabled();
    fireEvent.keyDown(nativeRow('tool_00'), { key: 'm', altKey: true });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '新建分组' }));
    expect(within(screen.getByRole('combobox')).queryByRole('option', { name: 'tool_00' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: '取消' }));
    fireEvent.keyDown(nativeRow('tool_01'), { key: 'm', altKey: true });
    fireEvent.change(screen.getByRole('combobox'), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_01', { group: null }));
  });

  it.each(['move', 'create'])('checks fresh tool ownership before a selected-row %s', async (operation) => {
    await mount();
    mocks.get.mockResolvedValue({ data: { ...inventory[0], group_readonly: true } });
    if (operation === 'move') fireEvent.keyDown(nativeRow('tool_00'), { key: 'm', altKey: true });
    else {
      fireEvent.click(screen.getByRole('button', { name: '新建分组' }));
      fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'New' } });
      fireEvent.change(screen.getByRole('combobox'), { target: { value: 'tool_00' } });
    }
    fireEvent.click(screen.getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('以下工具的分组不能修改：tool_00'));
    expect(mocks.patch).not.toHaveBeenCalled();
  });

  it.each(['rename', 'delete'])('finds a locked tool beyond page 200 before whole-group %s', async (operation) => {
    inventory = Array.from({ length: 205 }, (_, index) => ({ ...inventory[0], name: `tool_${String(index).padStart(2, '0')}`, group: 'Alpha', group_readonly: index === 204 }));
    await mount();
    fireEvent.click(screen.getByRole('button', { name: operation === 'rename' ? '重命名分组 Alpha' : '删除分组 Alpha' }));
    if (operation === 'rename') {
      fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'New' } });
      fireEvent.click(screen.getByRole('button', { name: '保存' }));
    }
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('tool_204'));
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: 'Alpha', offset: 200, limit: 200 }));
    expect(mocks.patch).not.toHaveBeenCalled();
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it.each([
    ['rename', 'search'], ['delete', 'search'], ['rename', 'local'], ['delete', 'local'],
  ])('audits hidden locked members before %s under the %s filter', async (operation, filter) => {
    inventory[29].group_readonly = true;
    inventory[29].source = 'api';
    await mount();
    if (filter === 'search') {
      fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_00' } });
      await screen.findByRole('button', { name: 'Alpha 1' });
    } else {
      fireEvent.click(screen.getByRole('button', { name: /^本地工具/ }));
      await screen.findByRole('button', { name: 'Alpha 29' });
    }
    fireEvent.click(screen.getByRole('button', { name: operation === 'rename' ? '重命名分组 Alpha' : '删除分组 Alpha' }));
    if (operation === 'rename') {
      fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'New' } });
      fireEvent.click(screen.getByRole('button', { name: '保存' }));
    }
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('tool_29'));
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: 'Alpha', q: undefined, source: undefined, limit: 200 }));
    expect(mocks.patch).not.toHaveBeenCalled();
    expect(window.confirm).not.toHaveBeenCalled();
  });

  it('deletes with one explicit filtered-scope confirmation and preserves a still-existing selection', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_00' } });
    await screen.findByRole('button', { name: 'Alpha 1' });
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: null }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 0' })).toHaveAttribute('aria-pressed', 'true'));
    expect(window.confirm).toHaveBeenCalledTimes(1);
    const confirmation = vi.mocked(window.confirm).mock.calls[0][0]!;
    expect(confirmation).toContain('tool_00');
    expect(confirmation).not.toContain('tool_01');
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ limit: 1, group: undefined, q: undefined }));
    expect(inventory[1].group).toBe('Alpha');
  });

  it('clears a filtered selection only after the unfiltered summary confirms the last member left', async () => {
    inventory.forEach((tool, index) => { if (index > 0 && tool.group === 'Alpha') tool.group = 'Beta'; });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 1' }));
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_00' } });
    await waitFor(() => expect(mocks.listPage).toHaveBeenLastCalledWith(expect.objectContaining({ group: 'Alpha', q: 'tool_00' })));
    await screen.findByRole('button', { name: 'Alpha 1' });
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: '全部 1' })).toHaveAttribute('aria-pressed', 'true'));
    expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ limit: 1, group: undefined, q: undefined }));
  });

  it('keeps a group and its selection when its last tool moves out, until the group is deleted', async () => {
    inventory.forEach((tool, index) => { if (index > 0 && tool.group === 'Alpha') tool.group = 'Beta'; });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 1' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 1' })).toHaveAttribute('aria-pressed', 'true'));
    fireEvent.keyDown(nativeRow('tool_00'), { key: 'm', altKey: true });
    fireEvent.change(screen.getByRole('combobox'), { target: { value: 'Beta' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: 'Beta' }));
    await screen.findByRole('button', { name: 'Beta 60' });
    // Before (BUG-1b1a6dc37b955db0) Alpha disappeared here and the page went back to All.
    expect(screen.getByRole('button', { name: 'Alpha 0' })).toHaveAttribute('aria-pressed', 'true');
    expect(pluginGroupsFake.lists.get('tool')).toEqual(['Alpha', 'Beta']);

    // Deleting the empty group asks nothing, writes no tool and leaves it for All.
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    await waitFor(() => expect(screen.queryByRole('button', { name: /^Alpha / })).not.toBeInTheDocument());
    expect(screen.getByRole('button', { name: '全部 61' })).toHaveAttribute('aria-pressed', 'true');
    expect(pluginGroupsFake.lists.get('tool')).toEqual(['Beta']);
    expect(window.confirm).not.toHaveBeenCalled();
    expect(mocks.patch).toHaveBeenCalledTimes(1);
  });

  it('writes nothing to the page list when deleting a group is declined (Codex MF5)', async () => {
    vi.mocked(window.confirm).mockReturnValue(false);
    await mount();
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_45' } });
    await screen.findByRole('button', { name: 'Beta 1' });
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Beta' }));
    await waitFor(() => expect(window.confirm).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.getByRole('button', { name: '新建分组' })).toBeEnabled());
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: '' } });
    await screen.findByRole('button', { name: 'Alpha 30' });
    expect(toolNavNames()).toEqual(['Alpha', 'Beta']);
    expect(pluginGroupsFake.calls.filter((call) => call.op !== 'get')).toEqual([]);
    expect(pluginGroupsFake.lists.has('tool')).toBe(false);
    expect(mocks.patch).not.toHaveBeenCalled();
  });

  it.each([[true, 'Beta 30'], [false, '全部 61']] as const)('leaves the group picked while a delete saves the tools, though the page showed a new side bar meanwhile (picked: %s, Codex recheck)', async (pick, after) => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 30' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 30' })).toHaveAttribute('aria-pressed', 'true'));
    // The tools are saved one by one: the first one waits, so a group can be picked meanwhile.
    let release!: () => void;
    const held = new Promise<void>((resolve) => { release = resolve; });
    const save = mocks.patch.getMockImplementation()!;
    mocks.patch.mockImplementationOnce(async (...args: unknown[]) => { await held; return save(...args); });
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledTimes(1));
    if (pick) {
      // Beta was never loaded: the page shows its loading state, then a new side bar.
      fireEvent.click(screen.getByRole('button', { name: 'Beta 30' }));
      await waitFor(() => expect(mocks.listPage).toHaveBeenCalledWith(expect.objectContaining({ group: 'Beta' })));
      await waitFor(() => expect(screen.getByRole('button', { name: 'Beta 30' })).toHaveAttribute('aria-pressed', 'true'));
    }
    release();
    await waitFor(() => expect(pluginGroupsFake.lists.get('tool')).toEqual(['Beta']));
    // Past the delete's last step (it ends right after the list answers).
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(mocks.patch).toHaveBeenCalledTimes(30);
    await waitFor(() => expect(screen.getByRole('button', { name: after })).toHaveAttribute('aria-pressed', 'true'));
  });

  it.each(['rename', 'delete'] as const)('leaves a kept group as it is in the page list when a filter hides its tools on %s (Codex MF2)', async (operation) => {
    pluginGroupsFake.lists.set('tool', ['Alpha', 'Beta']);
    await mount();
    const change = () => {
      if (operation === 'delete') { fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' })); return; }
      fireEvent.click(screen.getByRole('button', { name: '重命名分组 Alpha' }));
      fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'Gamma' } });
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    };
    // None of Alpha's 30 tools match: it shows with 0 but is not empty, so nothing changes.
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_45' } });
    await screen.findByRole('button', { name: 'Alpha 0' });
    change();
    expect(await screen.findByRole('alert')).toHaveTextContent(zhGroups.errors.hiddenByFilter.replace('{{noun}}', '工具'));
    expect(pluginGroupsFake.lists.get('tool')).toEqual(['Alpha', 'Beta']);
    expect(mocks.patch).not.toHaveBeenCalled();
    if (operation === 'rename') fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '取消' }));

    // Ten match: only those change, after the one confirmation; Alpha keeps its name and place.
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_0' } });
    await screen.findByRole('button', { name: 'Alpha 10' });
    change();
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledTimes(10));
    await waitFor(() => expect(screen.getByRole('button', { name: '新建分组' })).toBeEnabled());
    expect(window.confirm).toHaveBeenCalledTimes(1);
    expect(pluginGroupsFake.lists.get('tool')).toEqual(['Alpha', 'Beta']);
    expect(inventory[0].group).toBe(operation === 'rename' ? 'Gamma' : null);
    expect(inventory[10].group).toBe('Alpha');
  });

  it('checks a new empty group against every tool, also those a filter hides (Codex MF4)', async () => {
    await mount();
    fireEvent.change(screen.getByPlaceholderText(zhTool.search.placeholder), { target: { value: 'tool_45' } });
    await screen.findByRole('button', { name: 'Beta 1' });
    expect(toolNavNames()).toEqual(['Beta']);
    fireEvent.click(screen.getByRole('button', { name: '新建分组' }));
    fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: 'Alpha' } });
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent(zhGroups.validation.duplicate));
    expect(pluginGroupsFake.calls.filter((call) => call.op !== 'get')).toEqual([]);
    expect(pluginGroupsFake.lists.has('tool')).toBe(false);
  });

  it('makes a new group before its first tool leaves the selected one, and keeps the tool when it is refused (Codex MF3)', async () => {
    inventory.forEach((tool, index) => { if (index > 0 && tool.group === 'Alpha') tool.group = 'Beta'; });
    await mount();
    fireEvent.click(screen.getByRole('button', { name: 'Alpha 1' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Alpha 1' })).toHaveAttribute('aria-pressed', 'true'));
    const create = (name: string) => {
      fireEvent.click(screen.getByRole('button', { name: '新建分组' }));
      fireEvent.change(screen.getByRole('textbox', { name: '分组名称' }), { target: { value: name } });
      fireEvent.change(within(screen.getByRole('dialog')).getByRole('combobox'), { target: { value: 'tool_00' } });
      fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '保存' }));
    };
    // Another page has just made an empty Gamma: refused, and tool_00 stays in Alpha.
    pluginGroupsFake.lists.set('tool', ['Gamma']);
    create('Gamma');
    expect(await screen.findByRole('alert')).toHaveTextContent('已有同名分组');
    expect(mocks.patch).not.toHaveBeenCalled();
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '取消' }));

    create('Delta');
    await waitFor(() => expect(mocks.patch).toHaveBeenCalledExactlyOnceWith('/api/tools/tool_00', { group: 'Delta' }));
    await screen.findByRole('button', { name: 'Delta 1' });
    expect(screen.getByRole('button', { name: 'Alpha 0' })).toHaveAttribute('aria-pressed', 'true');
    expect(pluginGroupsFake.lists.get('tool')).toEqual(['Gamma', 'Alpha', 'Beta', 'Delta']);
  });

  it('cancels the single native delete confirmation without a preview dialog or writes', async () => {
    vi.mocked(window.confirm).mockReturnValue(false);
    await mount();
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    await waitFor(() => expect(window.confirm).toHaveBeenCalledTimes(1));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mocks.patch).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Alpha 30' })).toBeInTheDocument();
  });

  it('reports actual partial failures and recomputes both group counts', async () => {
    const original = mocks.patch.getMockImplementation()!;
    mocks.patch.mockImplementation((url, body) => url === '/api/tools/tool_02' ? Promise.reject(new Error('read-only filesystem')) : original(url, body));
    await mount();
    fireEvent.click(screen.getByRole('button', { name: '删除分组 Alpha' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('已保存 29 个，失败 1 个。'));
    expect(screen.getByRole('alert')).toHaveTextContent('tool_02：read-only filesystem');
    expect(mocks.patch).toHaveBeenCalledTimes(30);
    expect(screen.getByRole('button', { name: 'Alpha 1' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '未分组 30' })).toBeInTheDocument();
    expect(inventory[0].group).toBeNull();
    expect(inventory[2].group).toBe('Alpha');
  });

  it('permits filtering but gates native settings writes for non-admins', async () => {
    mocks.auth.role = 'member';
    pluginGroupsFake.state.role = 'member';
    await mount();
    const dataTransfer = { setData: vi.fn() };
    expect(fireEvent.dragStart(nativeRow('tool_00'), { dataTransfer })).toBe(false);
    expect(dataTransfer.setData).not.toHaveBeenCalled();
    fireEvent.click(within(nativeRow('tool_00')).getByRole('button', { name: zhGroups.editGroup }));
    expect(mocks.toastWarning).toHaveBeenLastCalledWith(zhGroups.readOnly.admin);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '新建分组' })).toBeDisabled();
    expect(screen.getByRole('button', { name: '重命名分组 Alpha' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Beta 30' }));
    await screen.findByRole('button', { name: 'tool_30' });
    expect(mocks.patch).not.toHaveBeenCalled();
  });

  it('keeps Local category filtering and tab-specific view preferences', async () => {
    await mount();
    fireEvent.click(screen.getByRole('button', { name: '卡片视图' }));
    fireEvent.click(screen.getByRole('button', { name: /^本地工具/ }));
    await screen.findByRole('button', { name: /^tool_00 / });
    expect(screen.getByRole('button', { name: '列表视图' })).toHaveAttribute('aria-pressed', 'true');
    const requests = mocks.listPage.mock.calls.length;
    fireEvent.click(screen.getByRole('button', { name: `${zhTool.category.file} (12)` }));
    expect(screen.queryByRole('button', { name: /^tool_00 / })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /^tool_01 / })).toBeInTheDocument();
    expect(mocks.listPage).toHaveBeenCalledTimes(requests);
    const row = nativeRow('tool_01');
    const name = within(row).getByRole('button', { name: /^tool_01 / }).textContent ?? '';
    fireEvent.click(screen.getByRole('button', { name: '卡片视图' }));
    const card = nativeRow('tool_01');
    expect(card).toHaveAttribute('data-testid', 'local-tool-card-tool_01');
    expect(name).toContain('Complete description 1');
    ['tool_01', 'Complete description 1', zhTool.source.local, zhTool.enabledBadge.enabled].forEach((field) => expect(card.textContent).toContain(field));
    expect(within(card).getByRole('switch', { name: zhTool.card.enabledSwitch })).toHaveAttribute('aria-checked', 'true');
    fireEvent.click(screen.getByRole('button', { name: /^全量工具/ }));
    await screen.findByTestId('tool-card-tool_00');
    expect(screen.getByRole('button', { name: '卡片视图' })).toHaveAttribute('aria-pressed', 'true');
  });
});
