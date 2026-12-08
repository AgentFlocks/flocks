import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Link } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import WorkspacePage from './index';
import { renderWithRouter } from '@/test/helpers';

vi.mock('./KnowledgeTab', () => ({
  default: ({ active }: { active: boolean }) => active ? <div>Knowledge pane</div> : null,
}));

const mocks = vi.hoisted(() => ({
  list: vi.fn(),
  readFile: vi.fn(),
  writeFile: vi.fn(),
  deleteFile: vi.fn(),
  deleteDir: vi.fn(),
  upload: vi.fn(),
  createDir: vi.fn(),
  reveal: vi.fn(),
  listMemory: vi.fn(),
  listVisibleProjects: vi.fn(),
  readMemoryFile: vi.fn(),
  writeMemoryFile: vi.fn(),
  confirm: vi.fn(),
  toastSuccess: vi.fn(),
  toastError: vi.fn(),
}));

const pdfMocks = vi.hoisted(() => {
  const renderPage = vi.fn(() => ({ promise: Promise.resolve(), cancel: vi.fn() }));
  const getPage = vi.fn(() => Promise.resolve({
    getViewport: () => ({ width: 600, height: 800 }),
    render: renderPage,
  }));
  const destroyDocument = vi.fn();
  const destroyTask = vi.fn();
  const getDocument = vi.fn(() => ({
    promise: Promise.resolve({
      numPages: 3,
      getPage,
      destroy: destroyDocument,
    }),
    destroy: destroyTask,
  }));
  return {
    getDocument,
    getPage,
    renderPage,
    destroyDocument,
    destroyTask,
  };
});

const translations: Record<string, string> = {
  description: 'Workspace files',
  'tabs.files': 'Files',
  'tabs.memory': 'Memory',
  'files.columns.name': 'Name',
  'files.columns.size': 'Size',
  'files.columns.modified': 'Modified',
  'files.refresh': 'Refresh',
  'files.newDir': 'New directory',
  'files.upload': 'Upload',
  'files.back': 'Back',
  'files.delete': 'Delete',
  'files.download': 'Download',
  'files.reveal': 'Open containing folder',
  'files.downloadFile': 'Download file',
  'files.binaryPreview': 'Binary file cannot be previewed',
  'files.truncatedPreview': 'Preview truncated to first {{limit}}',
  'files.preview.previewMode': 'Preview',
  'files.preview.sourceMode': 'Source',
  'files.preview.fullscreen': 'Fullscreen preview',
  'files.preview.resize': 'Drag to resize preview',
  'files.preview.htmlSandbox': 'HTML sandboxed',
  'files.preview.jsonParseFailed': 'JSON parse failed',
  'files.preview.jsonlParseFailed': '{{count}} JSONL lines failed',
  'files.preview.csvTruncated': 'Preview limited to {{rows}} rows and {{columns}} columns.',
  'files.preview.pdfLoading': 'Loading PDF',
  'files.preview.pdfRendering': 'Rendering page',
  'files.preview.pdfLoadFailed': 'Failed to load PDF preview',
  'files.preview.pdfCanvasUnavailable': 'Canvas unavailable',
  'files.preview.pageIndicator': '{{page}} / {{total}}',
  'files.preview.previousPage': 'Previous page',
  'files.preview.nextPage': 'Next page',
  'files.preview.zoomIn': 'Zoom in',
  'files.preview.zoomOut': 'Zoom out',
  'files.preview.unsupportedTitle': 'This file cannot be previewed',
  'files.preview.unsupportedDesc': 'Download it or open containing folder',
  'files.emptyDir': 'Empty directory',
  'files.search': 'Search this folder…',
  'files.searchHint': 'Filters this folder by name',
  'files.noMatch': 'No match in this folder',
  'files.dropHere': 'Drop files here',
  'files.uploading': 'Uploading',
  'files.edit': 'Edit',
  'files.save': 'Save',
  'files.cancel': 'Cancel',
  'files.close': 'Close',
  'files.create': 'Create',
  'files.dirNamePlaceholder': 'Folder name',
  'files.confirm.deleteTitle': 'Delete file',
  'files.confirm.deleteBtn': 'Delete',
  'files.toast.deleteSuccess': 'Deleted',
  'files.toast.deleteFailed': 'Delete failed',
  'files.toast.loadDirFailed': 'Load directory failed',
  'files.toast.saveSuccess': 'Saved successfully',
  'files.toast.saveFailed': 'Failed to save',
};

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    // Return a fresh function every render to mimic unstable hook dependencies.
    t: (key: string, params?: Record<string, unknown>) => {
      if (key === 'files.confirm.deleteDesc') {
        return `Delete ${params?.name ?? ''}`;
      }
      if (key === 'files.truncatedPreview') {
        return `Preview truncated to first ${params?.limit ?? ''}`;
      }
      if (key === 'files.preview.jsonlParseFailed') {
        return `${params?.count ?? ''} JSONL lines failed`;
      }
      if (key === 'files.preview.csvTruncated') {
        return `Preview limited to ${params?.rows ?? ''} rows and ${params?.columns ?? ''} columns.`;
      }
      if (key === 'files.preview.pageIndicator') {
        return `${params?.page ?? ''} / ${params?.total ?? ''}`;
      }
      return translations[key] ?? key;
    },
    i18n: { language: 'en-US' },
  }),
}));

vi.mock('pdfjs-dist', () => ({
  GlobalWorkerOptions: {},
  getDocument: pdfMocks.getDocument,
}));

vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?url', () => ({
  default: '/pdf.worker.min.mjs',
}));

vi.mock('@/components/common/Toast', () => ({
  useToast: () => ({
    success: mocks.toastSuccess,
    error: mocks.toastError,
  }),
}));

Object.defineProperty(HTMLCanvasElement.prototype, 'getContext', {
  configurable: true,
  value: vi.fn(() => ({})),
});

vi.mock('@/components/common/ConfirmDialog', () => ({
  useConfirm: () => mocks.confirm,
}));

vi.mock('@/components/common/PageHeader', () => ({
  default: ({ title, description }: { title: string; description: string }) => (
    <div>
      <h1>{title}</h1>
      <p>{description}</p>
    </div>
  ),
}));

vi.mock('@/components/common/LoadingSpinner', () => ({
  default: () => <div>Loading...</div>,
}));

vi.mock('@/api/workspace', async () => {
  const actual = await vi.importActual<typeof import('@/api/workspace')>('@/api/workspace');
  return {
    ...actual,
    workspaceAPI: {
      ...actual.workspaceAPI,
      list: mocks.list,
      readFile: mocks.readFile,
      writeFile: mocks.writeFile,
      deleteFile: mocks.deleteFile,
      deleteDir: mocks.deleteDir,
      upload: mocks.upload,
      createDir: mocks.createDir,
      reveal: mocks.reveal,
      listMemory: mocks.listMemory,
      listVisibleProjects: mocks.listVisibleProjects,
      readMemoryFile: mocks.readMemoryFile,
      writeMemoryFile: mocks.writeMemoryFile,
      downloadUrl: (path: string) => `/api/workspace/download?path=${encodeURIComponent(path)}`,
      previewUrl: (path: string) => `/api/workspace/preview?path=${encodeURIComponent(path)}`,
      memoryDownloadUrl: (path: string) => `/api/workspace/memory/download?path=${encodeURIComponent(path)}`,
      memoryPreviewUrl: (path: string) => `/api/workspace/memory/preview?path=${encodeURIComponent(path)}`,
    },
  };
});

function directory(name: string, path: string) {
  return {
    name,
    path,
    type: 'directory' as const,
    modified_at: 1710000000,
  };
}

function file(name: string, path: string, isTextFile = true, editable = isTextFile) {
  return {
    name,
    path,
    type: 'file' as const,
    size: 24,
    modified_at: 1710000000,
    is_text_file: isTextFile,
    editable,
  };
}

describe('WorkspacePage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mocks.list.mockResolvedValue({ data: [] });
    mocks.readFile.mockResolvedValue({ data: { content: '' } });
    mocks.writeFile.mockResolvedValue({ data: { written: true } });
    mocks.deleteFile.mockResolvedValue({ data: { deleted: true } });
    mocks.deleteDir.mockResolvedValue({ data: { deleted: true } });
    mocks.upload.mockResolvedValue({ data: { uploaded: [] } });
    mocks.createDir.mockResolvedValue({ data: { created: true } });
    mocks.reveal.mockResolvedValue({ data: { opened: true } });
    mocks.listMemory.mockResolvedValue({ data: [] });
    mocks.listVisibleProjects.mockResolvedValue({ data: [] });
    mocks.readMemoryFile.mockResolvedValue({ data: { content: '' } });
    mocks.writeMemoryFile.mockResolvedValue({ data: { written: true } });
    mocks.confirm.mockResolvedValue(true);
  });

  it('opens a direct memory link on the memory tab', async () => {
    renderWithRouter(<WorkspacePage />, { routerProps: { initialEntries: ['/workspace?tab=memory'] } });
    await waitFor(() => expect(mocks.listMemory).toHaveBeenCalled());
    expect(mocks.list).not.toHaveBeenCalled();
    expect(screen.getByRole('heading', { name: 'Memory' })).toBeInTheDocument();
  });

  it.each(['/workspace', '/workspace?tab=knowledge'])('点击文件目录导航回到文件管理：%s', async initialEntry => {
    const user = userEvent.setup();
    renderWithRouter(<><Link to="/workspace">File directory</Link><WorkspacePage /></>, {
      routerProps: { initialEntries: [initialEntry] },
    });
    if (initialEntry === '/workspace') {
      expect(await screen.findByRole('button', { name: 'New directory' })).toBeInTheDocument();
      await user.click(screen.getByRole('button', { name: 'tabs.knowledge' }));
    }
    expect(screen.getByText('Knowledge pane')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'New directory' })).not.toBeInTheDocument();
    await user.click(screen.getByRole('link', { name: 'File directory' }));
    expect(await screen.findByRole('button', { name: 'New directory' })).toBeInTheDocument();
    expect(screen.queryByText('Knowledge pane')).not.toBeInTheDocument();
  });

  it('删除子目录文件后保持在当前目录，不会重新加载根目录', async () => {
    let reportsListCount = 0;
    mocks.list.mockImplementation((path = '') => {
      if (path === '') {
        return Promise.resolve({ data: [directory('reports', 'reports')] });
      }
      if (path === 'reports') {
        reportsListCount += 1;
        return Promise.resolve({
          data: reportsListCount === 1
            ? [file('triage_result_001.jsonl', 'reports/triage_result_001.jsonl')]
            : [],
        });
      }
      return Promise.resolve({ data: [] });
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('reports'));
    expect(await screen.findByText('triage_result_001.jsonl')).toBeInTheDocument();

    await user.click(screen.getByTitle('Delete'));

    await waitFor(() => {
      expect(mocks.deleteFile).toHaveBeenCalledWith('reports/triage_result_001.jsonl');
    });

    await waitFor(() => {
      expect(screen.getByText('Empty directory')).toBeInTheDocument();
    });

    expect(mocks.list.mock.calls.filter(([path]) => path === '')).toHaveLength(1);
    expect(mocks.list.mock.calls.filter(([path]) => path === 'reports')).toHaveLength(2);
    expect(mocks.toastSuccess).toHaveBeenCalledWith('Deleted');
  });

  it('进入 outputs 后默认按名称倒序显示目录', async () => {
    mocks.list.mockImplementation((path = '') => {
      if (path === '') {
        return Promise.resolve({ data: [directory('outputs', 'outputs')] });
      }
      if (path === 'outputs') {
        return Promise.resolve({
          data: [
            directory('2026-09-06', 'outputs/2026-09-06'),
            directory('2026-09-07', 'outputs/2026-09-07'),
          ],
        });
      }
      return Promise.resolve({ data: [] });
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('outputs'));

    await waitFor(() => {
      const rows = screen.getAllByText(/2026-09-0[67]/);
      expect(rows.map((row) => row.textContent)).toEqual(['2026-09-07', '2026-09-06']);
    });
  });

  it('大文件预览被截断时显示提示并禁用编辑', async () => {
    mocks.list.mockResolvedValue({
      data: [file('events.jsonl', 'events.jsonl')],
    });
    mocks.readFile.mockResolvedValue({
      data: {
        path: 'events.jsonl',
        content: '{"id":1}\n',
        truncated: true,
        preview_limit_bytes: 16,
        size: 1024,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('events.jsonl'));

    expect(await screen.findByText('Preview truncated to first 16 B')).toBeInTheDocument();
    expect(screen.getByText(/"id": 1/)).toBeInTheDocument();
    expect(screen.queryByTitle('Edit')).not.toBeInTheDocument();
  });

  it('文件列表仅在选中文件时展开共享预览，关闭后恢复完整列表', async () => {
    mocks.list.mockResolvedValue({ data: [file('notes.md', 'notes.md')] });
    mocks.readFile.mockResolvedValue({ data: { content: '# Notes', truncated: false } });
    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    expect(screen.queryByRole('button', { name: 'Drag to resize preview' })).not.toBeInTheDocument();
    const filename = await screen.findByText('notes.md');
    await user.click(filename);
    expect(await screen.findByRole('heading', { name: 'Notes' })).toBeInTheDocument();
    const preview = screen.getByRole('button', { name: 'Drag to resize preview' }).parentElement!;
    expect(preview).toHaveStyle({ minWidth: '420px' });
    expect(filename.closest('tr')).toHaveClass('bg-slate-100');
    expect(within(preview).getByText('24 B').parentElement).toHaveClass('px-4', 'py-1.5');
    expect(within(preview).getByTitle('notes.md').parentElement).toHaveClass('px-4', 'py-2.5');
    expect(within(preview).getByTitle('Edit')).toBeInTheDocument();
    expect(within(preview).getByTitle('Open containing folder')).toBeInTheDocument();

    await user.click(within(preview).getByTitle('Close'));
    expect(screen.queryByRole('button', { name: 'Drag to resize preview' })).not.toBeInTheDocument();
    expect(screen.getByText('notes.md').closest('tr')).not.toHaveClass('bg-slate-100');
  });

  it('Markdown 文件默认渲染预览，并可打开全屏预览', async () => {
    mocks.list.mockResolvedValue({
      data: [file('README.md', 'README.md')],
    });
    mocks.readFile.mockResolvedValue({
      data: {
        path: 'README.md',
        content: '# Hello\n\n**World**',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('README.md'));

    expect(await screen.findByRole('heading', { name: 'Hello' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Preview' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Source' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Drag to resize preview' })).toBeInTheDocument();

    await user.click(screen.getByTitle('Fullscreen preview'));
    expect(screen.getAllByRole('heading', { name: 'Hello' })).toHaveLength(2);
  });

  it('JSON 文件默认格式化显示，并可切换源码', async () => {
    mocks.list.mockResolvedValue({
      data: [file('payload.json', 'payload.json')],
    });
    mocks.readFile.mockResolvedValue({
      data: {
        path: 'payload.json',
        content: '{"message":"ok","count":2}',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('payload.json'));

    expect(await screen.findByText(/"message": "ok"/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Source' }));
    expect(screen.getByText('{"message":"ok","count":2}')).toBeInTheDocument();
  });

  it('CSV 文件默认展示表格，并可切换源码', async () => {
    mocks.list.mockResolvedValue({
      data: [file('table.csv', 'table.csv')],
    });
    mocks.readFile.mockResolvedValue({
      data: {
        path: 'table.csv',
        content: 'name,count\nalpha,2\n"beta, inc",5',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('table.csv'));

    expect(await screen.findByRole('columnheader', { name: 'name' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'count' })).toBeInTheDocument();
    expect(screen.getByText('alpha')).toBeInTheDocument();
    expect(screen.getByText('beta, inc')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Source' }));
    expect(screen.getByText(/name,count/)).toBeInTheDocument();
  });

  it('limits large CSV previews to a bounded number of rows', async () => {
    mocks.list.mockResolvedValue({
      data: [file('large.csv', 'large.csv')],
    });
    const content = ['name,count', ...Array.from({ length: 1_100 }, (_, index) => `row-${index},${index}`)].join('\n');
    mocks.readFile.mockResolvedValue({
      data: { path: 'large.csv', content, truncated: false },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);
    await user.click(await screen.findByText('large.csv'));

    expect(await screen.findByText('Preview limited to 1000 rows and 100 columns.')).toBeInTheDocument();
    const previewTable = screen.getAllByRole('table').find(
      (table) => within(table).queryByText('row-0'),
    );
    expect(previewTable).toBeDefined();
    expect(within(previewTable!).getAllByRole('row')).toHaveLength(1_000);
  });

  it('PDF 文件使用 inline preview 地址展示', async () => {
    mocks.list.mockResolvedValue({
      data: [file('report.pdf', 'report.pdf', false)],
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('report.pdf'));

    await waitFor(() => {
      expect(pdfMocks.getDocument).toHaveBeenCalledWith({
        url: '/api/workspace/preview?path=report.pdf',
        withCredentials: true,
      });
    });
    expect(await screen.findByText('1 / 3')).toBeInTheDocument();
    expect(pdfMocks.getPage).toHaveBeenCalledWith(1);
    expect(pdfMocks.renderPage).toHaveBeenCalled();
    expect(screen.getByTitle('Previous page')).toBeDisabled();
    expect(screen.getByTitle('Next page')).toBeEnabled();
  });

  it('mounts only the active PDF page window for very large documents', async () => {
    pdfMocks.getDocument.mockReturnValueOnce({
      promise: Promise.resolve({
        numPages: 2_000,
        getPage: pdfMocks.getPage,
        destroy: pdfMocks.destroyDocument,
      }),
      destroy: pdfMocks.destroyTask,
    });
    mocks.list.mockResolvedValue({
      data: [file('large.pdf', 'large.pdf', false)],
    });

    const user = userEvent.setup();
    const { container } = renderWithRouter(<WorkspacePage />);
    await user.click(await screen.findByText('large.pdf'));
    await screen.findByText('1 / 2000');

    expect(container.querySelectorAll('canvas').length).toBeLessThanOrEqual(5);
  });

  it('Memory Markdown 文件复用预览渲染和全屏预览', async () => {
    mocks.listMemory.mockResolvedValue({
      data: [file('MEMORY.md', 'MEMORY.md')],
    });
    mocks.readMemoryFile.mockResolvedValue({
      data: {
        path: 'MEMORY.md',
        content: '# Memory\n\n**Fact**',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(screen.getByRole('button', { name: 'Memory' }));
    await user.click(await screen.findByText('MEMORY.md'));

    expect(await screen.findAllByRole('heading', { name: 'Memory' })).toHaveLength(2);
    expect(screen.getByRole('button', { name: 'Preview' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Source' })).toBeInTheDocument();

    await user.click(screen.getByTitle('Fullscreen preview'));
    expect(screen.getAllByRole('heading', { name: 'Memory' })).toHaveLength(3);
  });

  it('Memory Daily 文件复用编辑器并保存到 Memory API', async () => {
    mocks.listMemory.mockResolvedValue({
      data: [{
        ...directory('daily', 'daily'),
        children: [file('2026-08-03.md', 'daily/2026-08-03.md')],
      }],
    });
    mocks.readMemoryFile.mockResolvedValue({
      data: {
        path: 'daily/2026-08-03.md',
        content: '# Daily\n\nOld content',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(screen.getByRole('button', { name: 'Memory' }));
    await user.click(await screen.findByText('daily'));
    await user.click(await screen.findByText('2026-08-03.md'));
    await user.click(await screen.findByTitle('Edit'));

    const editor = screen.getAllByRole('textbox').find(
      (element) => element.tagName === 'TEXTAREA',
    );
    expect(editor).toHaveValue('# Daily\n\nOld content');
    if (!editor) throw new Error('Memory editor not found');
    await user.clear(editor);
    await user.type(editor, '# Daily\n\nUpdated content');
    await user.click(screen.getByTitle('Save'));

    await waitFor(() => {
      expect(mocks.writeMemoryFile).toHaveBeenCalledWith(
        'daily/2026-08-03.md',
        '# Daily\n\nUpdated content',
      );
    });
    expect(mocks.toastSuccess).toHaveBeenCalledWith('Saved successfully');
  });

  it('Memory 文件按核心记忆、Project、Daily、其他根文件层级展示', async () => {
    mocks.listVisibleProjects.mockResolvedValue({
      data: [{
        id: 'prj_example',
        name: 'Flocks Raven',
        worktree: '/Users/test/workspace/flocks-raven',
      }],
    });
    mocks.listMemory.mockResolvedValue({
      data: [
        file('USER.md', 'USER.md'),
        file('MEMORY.md', 'MEMORY.md'),
        file('2026-04-07.md', '2026-04-07.md'),
        file('test.md', 'test.md'),
        {
          ...directory('daily', 'daily'),
          children: [file('2026-08-03.md', 'daily/2026-08-03.md')],
        },
        {
          ...directory('projects', 'projects'),
          children: [{
            ...directory('prj_example', 'projects/prj_example'),
            children: [file('MEMORY.md', 'projects/prj_example/MEMORY.md')],
          }, {
            ...directory('prj_stale', 'projects/prj_stale'),
            children: [file('MEMORY.md', 'projects/prj_stale/MEMORY.md')],
          }],
        },
      ],
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(screen.getByRole('button', { name: 'Memory' }));
    expect(await screen.findByText('USER.md')).toBeInTheDocument();
    expect(screen.getByText('MEMORY.md')).toBeInTheDocument();
    const projectMemory = screen.getByText('Flocks Raven / MEMORY.md');
    const daily = screen.getByText('daily');
    expect(projectMemory).toBeInTheDocument();
    expect(screen.queryByText('/Users/test/workspace/flocks-raven')).not.toBeInTheDocument();
    expect(daily).toBeInTheDocument();
    expect(screen.queryByText('projects')).not.toBeInTheDocument();
    expect(screen.queryByText('prj_stale/MEMORY.md')).not.toBeInTheDocument();
    expect(screen.getByText('2026-04-07.md')).toBeInTheDocument();
    expect(screen.getByText('test.md')).toBeInTheDocument();
    expect(
      projectMemory.compareDocumentPosition(daily) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      daily.compareDocumentPosition(screen.getByText('2026-04-07.md')) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(screen.queryByText('2026-08-03.md')).not.toBeInTheDocument();

    await user.click(projectMemory);
    expect(await screen.findByText('/Users/test/workspace/flocks-raven')).toBeInTheDocument();
  });

  it('Memory 根目录的其他文件和目录会显示但默认只读', async () => {
    mocks.listMemory.mockResolvedValue({
      data: [
        file('SHORT_MEMORY.md', 'SHORT_MEMORY.md', true, false),
        file('bak.txt', 'bak.txt', true, false),
        {
          ...directory('archive', 'archive'),
          children: [file('2026-08-18.md', 'archive/2026-08-18.md', true, false)],
        },
      ],
    });
    mocks.readMemoryFile.mockResolvedValue({
      data: {
        path: 'bak.txt',
        content: 'backup memory',
        truncated: false,
      },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(screen.getByRole('button', { name: 'Memory' }));
    await waitFor(() => {
      expect(mocks.listMemory).toHaveBeenCalled();
    });
    expect(screen.getByText('SHORT_MEMORY.md')).toBeInTheDocument();
    expect(screen.getByText('archive')).toBeInTheDocument();
    expect(screen.getByText('bak.txt')).toBeInTheDocument();

    const archiveButton = screen.getByText('archive').closest('button');
    if (!archiveButton) throw new Error('Archive memory row button not found');
    await user.click(archiveButton);
    expect(await screen.findByText('2026-08-18.md')).toBeInTheDocument();

    await user.click(screen.getByText('bak.txt'));
    expect(await screen.findByText('backup memory')).toBeInTheDocument();
    expect(mocks.readMemoryFile).toHaveBeenCalledWith('bak.txt');
    expect(screen.queryByTitle('Edit')).not.toBeInTheDocument();
    expect(pdfMocks.getDocument).not.toHaveBeenCalled();
  });

  it('Memory 文本文件快速切换时忽略过期读取结果', async () => {
    let resolveFirst!: (value: { data: { path: string; content: string; truncated: boolean } }) => void;
    const firstRead = new Promise<{ data: { path: string; content: string; truncated: boolean } }>((resolve) => {
      resolveFirst = resolve;
    });

    mocks.listMemory.mockResolvedValue({
      data: [
        file('USER.md', 'USER.md'),
        file('MEMORY.md', 'MEMORY.md'),
      ],
    });
    mocks.readMemoryFile.mockImplementation((path: string) => {
      if (path === 'USER.md') {
        return firstRead;
      }
      return Promise.resolve({
        data: {
          path: 'MEMORY.md',
          content: '# Second',
          truncated: false,
        },
      });
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(screen.getByRole('button', { name: 'Memory' }));
    await user.click(await screen.findByText('USER.md'));
    await user.click(await screen.findByText('MEMORY.md'));

    expect(await screen.findByRole('heading', { name: 'Second' })).toBeInTheDocument();

    resolveFirst({
      data: {
        path: 'USER.md',
        content: '# First',
        truncated: false,
      },
    });

    await waitFor(() => {
      expect(screen.queryByRole('heading', { name: 'First' })).not.toBeInTheDocument();
    });
    expect(screen.getByRole('heading', { name: 'Second' })).toBeInTheDocument();
  });

  it('不支持预览的文件显示下载和打开目录入口', async () => {
    mocks.list.mockResolvedValue({
      data: [file('archive.zip', 'archive.zip', false)],
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('archive.zip'));

    expect(screen.getByText('This file cannot be previewed')).toBeInTheDocument();
    expect(screen.getByText('Download file')).toBeInTheDocument();
    const revealButtons = screen.getAllByRole('button', { name: 'Open containing folder' });
    await user.click(revealButtons[revealButtons.length - 1]);
    expect(mocks.reveal).toHaveBeenCalledWith('archive.zip');
  });

  it('目录内容默认按名称升序，并支持按名称、大小和修改时间切换排序', async () => {
    mocks.list.mockResolvedValue({
      data: [
        { ...directory('beta', 'beta'), modified_at: 300 },
        { ...directory('alpha', 'alpha'), modified_at: 100 },
        { ...file('gamma.txt', 'gamma.txt'), size: 200, modified_at: 200 },
        { ...file('delta.txt', 'delta.txt'), size: 40, modified_at: 400 },
      ],
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    const alpha = await screen.findByText('alpha');
    const beta = screen.getByText('beta');
    const delta = screen.getByText('delta.txt');
    const gamma = screen.getByText('gamma.txt');

    expect(alpha.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(delta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(delta.compareDocumentPosition(gamma) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    // An ordinary directory keeps its content-sized columns and plain rows.
    expect(screen.getByRole('table')).not.toHaveClass('table-fixed');
    expect(screen.getByRole('table')).not.toHaveAttribute('aria-rowcount');

    await user.click(screen.getByRole('button', { name: 'Name' }));
    expect(gamma.compareDocumentPosition(delta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(delta.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(alpha) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Size' }));
    expect(alpha.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(delta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(delta.compareDocumentPosition(gamma) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Size' }));
    expect(gamma.compareDocumentPosition(delta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(delta.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(alpha) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Modified' }));
    expect(alpha.compareDocumentPosition(gamma) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(gamma.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(delta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();

    await user.click(screen.getByRole('button', { name: 'Modified' }));
    expect(delta.compareDocumentPosition(beta) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(beta.compareDocumentPosition(gamma) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(gamma.compareDocumentPosition(alpha) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  });

  it('文件管理按名称筛选当前目录：不分大小写，没有匹配时提示，刷新保留、进入别的目录清空', async () => {
    mocks.list.mockImplementation((path = '') => {
      if (path === '') {
        return Promise.resolve({
          data: [directory('Reports', 'Reports'), file('report-2026.md', 'report-2026.md'), file('notes.txt', 'notes.txt')],
        });
      }
      if (path === 'Reports') {
        return Promise.resolve({ data: [file('weekly.md', 'Reports/weekly.md'), file('daily.md', 'Reports/daily.md')] });
      }
      return Promise.resolve({ data: [] });
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);
    expect(await screen.findByText('notes.txt')).toBeInTheDocument();

    const search = screen.getByRole('textbox', { name: 'Search this folder…' });
    expect(search).toHaveAttribute('title', 'Filters this folder by name');
    await user.type(search, '  REPORT ');
    expect(screen.getByText('Reports')).toBeInTheDocument();
    expect(screen.getByText('report-2026.md')).toBeInTheDocument();
    expect(screen.queryByText('notes.txt')).not.toBeInTheDocument();

    // Refreshing the same directory keeps what was typed and what it filters.
    await user.click(screen.getByTitle('Refresh'));
    await waitFor(() => expect(mocks.list.mock.calls.filter(([path]) => path === '')).toHaveLength(2));
    expect(screen.getByRole('textbox', { name: 'Search this folder…' })).toHaveValue('  REPORT ');
    expect(screen.queryByText('notes.txt')).not.toBeInTheDocument();

    await user.clear(search);
    await user.type(search, 'zzz');
    expect(screen.getByText('No match in this folder')).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
    expect(screen.queryByText('Empty directory')).not.toBeInTheDocument();

    await user.clear(search);
    await user.type(search, 'rep');
    await user.click(screen.getByText('Reports'));
    expect(await screen.findByText('weekly.md')).toBeInTheDocument();
    expect(screen.getByText('daily.md')).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Search this folder…' })).toHaveValue('');
  });

  it('文件管理筛选时，分解形式保存的文件名也能用组合字符搜到', async () => {
    // macOS saves Café as Cafe + U+0301; what is typed is the composed É.
    mocks.list.mockResolvedValue({ data: [file('Cafe\u0301.txt', 'Cafe\u0301.txt'), file('notes.txt', 'notes.txt')] });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);
    expect(await screen.findByText('notes.txt')).toBeInTheDocument();

    await user.type(screen.getByRole('textbox', { name: 'Search this folder…' }), 'CAF\u00c9');
    expect(screen.getByText('Cafe\u0301.txt')).toBeInTheDocument();
    expect(screen.queryByText('notes.txt')).not.toBeInTheDocument();
  });

  it('几千个文件的目录只渲染视口附近的行，排序和打开文件照旧', async () => {
    // jsdom lays nothing out: the sizes the list pane and its rows have in a browser.
    const offsetHeight = vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
      if (this.tagName === 'TR') return this.dataset.index === undefined ? 0 : 39;
      return this.classList.contains('overflow-y-auto') ? 390 : 0;
    });
    const reports = Array.from({ length: 6000 }, (_, index) => {
      const name = `report-${String(index).padStart(5, '0')}.md`;
      return file(name, `outputs-big/${name}`);
    });
    mocks.list.mockImplementation((path = '') => Promise.resolve({
      data: path === '' ? [directory('outputs-big', 'outputs-big')] : reports,
    }));
    mocks.readFile.mockResolvedValue({ data: { content: '# last report' } });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);
    await user.click(await screen.findByText('outputs-big'));

    expect(await screen.findByText('report-00000.md')).toBeInTheDocument();
    expect(screen.getAllByRole('row').length).toBeLessThan(60);
    const table = screen.getByRole('table');
    expect(table).toHaveAttribute('aria-rowcount', '6001');
    expect(within(table).getAllByRole('row')[0]).toHaveAttribute('aria-rowindex', '1');
    // Columns sized by the rendered rows would shift while the list scrolls.
    expect(table).toHaveClass('table-fixed');
    expect(screen.queryByText('report-05999.md')).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Name' }));
    const last = await screen.findByText('report-05999.md');
    expect(screen.queryByText('report-00000.md')).not.toBeInTheDocument();
    expect(screen.getAllByRole('row').length).toBeLessThan(60);

    await user.click(last);
    await waitFor(() => expect(mocks.readFile).toHaveBeenCalledWith('outputs-big/report-05999.md'));
    expect(await screen.findByRole('button', { name: 'Fullscreen preview' })).toBeInTheDocument();
    offsetHeight.mockRestore();
  });

  it('文本文件保存后预览面板保持打开并显示新内容', async () => {
    mocks.list.mockResolvedValue({
      data: [file('notes.txt', 'notes.txt')],
    });
    mocks.readFile.mockResolvedValue({
      data: { path: 'notes.txt', content: 'old text', truncated: false },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByText('notes.txt'));
    await user.click(await screen.findByTitle('Edit'));

    const editor = screen.getAllByRole('textbox').find(
      (element) => element.tagName === 'TEXTAREA',
    );
    if (!editor) throw new Error('File editor not found');
    await user.clear(editor);
    await user.type(editor, 'new text');
    await user.click(screen.getByTitle('Save'));

    await waitFor(() => {
      expect(mocks.writeFile).toHaveBeenCalledWith('notes.txt', 'new text');
    });
    expect(mocks.toastSuccess).toHaveBeenCalledWith('Saved successfully');
    // The directory is reloaded for fresh sizes, but the saved file stays open.
    await waitFor(() => {
      expect(mocks.list.mock.calls).toHaveLength(2);
    });
    expect(screen.getByTitle('Close')).toBeInTheDocument();
    expect(screen.getByTitle('Edit')).toBeInTheDocument();
    expect(screen.getByText('new text')).toBeInTheDocument();
    expect(screen.getByText('8 B')).toBeInTheDocument();
  });

  it('新建目录名称为空时在输入框下方提示，不请求服务端', async () => {
    mocks.list.mockResolvedValue({ data: [] });
    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByTitle('New directory'));
    await user.type(screen.getByPlaceholderText('Folder name'), '   ');
    await user.click(screen.getByRole('button', { name: 'Create' }));

    expect(screen.getByRole('alert')).toHaveTextContent('files.dirNameRequired');
    expect(mocks.createDir).not.toHaveBeenCalled();
    await user.type(screen.getByPlaceholderText('Folder name'), 'reports');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('同名目录已存在时保留输入并提示改名', async () => {
    mocks.list.mockResolvedValue({ data: [] });
    mocks.createDir.mockResolvedValue({ data: { path: 'reports', created: false } });
    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByTitle('New directory'));
    await user.type(screen.getByPlaceholderText('Folder name'), 'reports');
    await user.click(screen.getByRole('button', { name: 'Create' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('files.dirNameExists');
    expect(screen.getByPlaceholderText('Folder name')).toHaveValue('reports');
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('同名文件占用时提示改名，不弹失败 toast', async () => {
    mocks.list.mockResolvedValue({ data: [] });
    mocks.createDir.mockRejectedValue({ response: { status: 409, data: { detail: 'A file already exists at: notes' } } });
    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByTitle('New directory'));
    await user.type(screen.getByPlaceholderText('Folder name'), 'notes');
    await user.click(screen.getByRole('button', { name: 'Create' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('files.dirNameTakenByFile');
    expect(mocks.toastError).not.toHaveBeenCalled();
  });

  it('新建目录失败时 toast 展示服务端 message（HTTPException 错误体）', async () => {
    mocks.list.mockResolvedValue({ data: [] });
    mocks.createDir.mockRejectedValue({
      message: 'Request failed with status code 400',
      response: { status: 400, data: { error: 'HTTPException', message: 'Path traversal detected: ../x' } },
    });

    const user = userEvent.setup();
    renderWithRouter(<WorkspacePage />);

    await user.click(await screen.findByTitle('New directory'));
    await user.type(screen.getByPlaceholderText('Folder name'), '../x');
    await user.click(screen.getByRole('button', { name: 'Create' }));

    await waitFor(() => {
      expect(mocks.createDir).toHaveBeenCalledWith('../x');
    });
    expect(mocks.toastError).toHaveBeenCalledWith('files.toast.createDirFailed', 'Path traversal detected: ../x');
  });
});
