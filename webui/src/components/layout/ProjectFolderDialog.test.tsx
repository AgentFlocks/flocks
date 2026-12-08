import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import ProjectFolderDialog, { joinFolderPath } from './ProjectFolderDialog';

const { apiGet, apiPost, apiPatch, toastMock } = vi.hoisted(() => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
  apiPatch: vi.fn(),
  toastMock: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@/api/client', () => ({ default: { get: apiGet, post: apiPost, patch: apiPatch } }));
vi.mock('@/components/common/Toast', () => ({ useToast: () => toastMock }));
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: (key: string) => key }) }));

interface Listing {
  path: string;
  parent: string | null;
  roots: { name: string; path: string }[];
  entries: { name: string; path: string }[];
  missing?: boolean;
}

const HOME = '/home/u';
const homeListing = (extra: Partial<Listing> = {}): Listing => ({
  path: HOME,
  parent: null,
  roots: [{ name: 'u', path: HOME }],
  entries: [{ name: 'projects', path: `${HOME}/projects` }],
  ...extra,
});

/** What the backend answers, keyed by the `path` it is asked for ('' = no path). */
function serveFolders(byPath: Record<string, Listing | Error>) {
  apiGet.mockImplementation((_url: string, config?: { params?: { path?: string } }) => {
    if (_url === '/api/project/workspace-root') return Promise.resolve({ data: {path: HOME, projectParent: HOME + '/projects'} });
    const answer = byPath[config?.params?.path ?? ''];
    if (!answer) return Promise.reject(new Error(`unexpected path ${config?.params?.path}`));
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve({ data: answer });
  });
}

/** An axios rejection carrying the backend's own error body. */
function httpError(status: number, message: string): Error {
  return Object.assign(new Error(`Request failed with status code ${status}`), {
    response: { status, data: { error: 'HTTPException', message } },
  });
}

const nameInput = () => screen.getByLabelText('history.projectName');
const directoryInput = () => screen.getByLabelText('history.folderPath');
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

async function renderDialog() {
  const onSaved = vi.fn();
  const onClose = vi.fn();
  render(<ProjectFolderDialog mode="create" onClose={onClose} onSaved={onSaved} />);
  await act(async () => {});
  return { onSaved, onClose };
}

describe('ProjectFolderDialog', () => {
  beforeEach(() => {
    vi.resetAllMocks();
  });

  it.each([
    ['/home/u/workspace', '/home/u/workspace/projects/AAA'],
    ['C:\\Flocks\\workspace', 'C:\\Flocks\\workspace\\projects\\AAA'],
  ])('uses the configured workspace %s', async (root, expected) => {
    apiGet.mockResolvedValue({ data: { path: root, projectParent: joinFolderPath(root, 'projects') } });
    await renderDialog();
    fireEvent.change(nameInput(), { target: { value: 'AAA' } });
    expect(directoryInput()).toHaveValue(expected);
    expect(screen.getByLabelText('history.projectIntro')).toHaveAttribute('rows', '3');
    expect(screen.getByRole('region', { name: 'history.context' })).toBeInTheDocument();
  });

  it('selects native paths and saves description and references with the workbench project', async () => {
    serveFolders({ '': homeListing() });
    const saved = { id: 'project-1' };
    apiPost
      .mockResolvedValueOnce({ data: { path: '/tmp/notes.txt' } })
      .mockResolvedValueOnce({ data: { path: '' } })
      .mockResolvedValueOnce({ data: { path: '/tmp/docs' } })
      .mockResolvedValueOnce({ data: saved });
    const { onSaved } = await renderDialog();
    fireEvent.change(nameInput(), { target: { value: 'AAA' } });
    fireEvent.change(screen.getByLabelText('history.projectIntro'), { target: { value: 'Test project' } });
    click('history.addFile');
    await waitFor(() => expect(screen.getByLabelText('history.filePath')).toHaveValue('/tmp/notes.txt'));
    click('history.addFolder');
    expect(apiPost).toHaveBeenCalledTimes(1);
    const draft = screen.getByRole('textbox', { name: 'session:context.folderPathPlaceholder' });
    const row = within(draft.parentElement!);
    const browse = row.getByRole('button', { name: 'history.chooseFolder' });
    const add = row.getByRole('button', { name: 'session:context.add' });
    expect(add).toBeDisabled();
    fireEvent.change(draft, { target: { value: '/tmp/manual' } });
    fireEvent.click(browse);
    await waitFor(() => expect(browse).toBeEnabled());
    expect(draft).toHaveValue('/tmp/manual');
    fireEvent.click(browse);
    await waitFor(() => expect(draft).toHaveValue('/tmp/docs'));
    expect(screen.getAllByLabelText('history.folderPath')).toHaveLength(1);
    fireEvent.click(add);
    expect(screen.getAllByLabelText('history.folderPath')).toHaveLength(2);
    click('history.addFolder');
    const next = screen.getByRole('textbox', { name: 'session:context.folderPathPlaceholder' });
    fireEvent.change(next, { target: { value: '/tmp/manual' } });
    fireEvent.keyDown(next, { key: 'Enter' });
    click('history.createFolder');
    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    expect(apiPost).toHaveBeenLastCalledWith('/api/project', {
      name: 'AAA',
      worktree: HOME + '/projects/AAA',
      description: 'Test project',
      references: [
        { kind: 'file', path: '/tmp/notes.txt' },
        { kind: 'folder', path: '/tmp/docs' },
        { kind: 'folder', path: '/tmp/manual' },
      ],
    });
  });

  it('edits the existing project and persists its updated context', async () => {
    const project = { id: 'p1', name: 'Old', worktree: '/work/old', description: 'Original',
      references: [{ kind: 'file' as const, path: '/work/brief.md' }] };
    apiGet.mockResolvedValue({ data: project });
    apiPatch.mockResolvedValue({ data: { ...project, name: 'New' } });
    const saved = vi.fn();
    render(<ProjectFolderDialog mode="rename" project={project} onSaved={saved} onClose={vi.fn()} />);
    await screen.findByDisplayValue('Original');
    expect(nameInput()).toHaveValue('Old');
    expect(screen.getByLabelText('history.filePath')).toHaveValue('/work/brief.md');
    fireEvent.change(nameInput(), { target: { value: 'New' } });
    fireEvent.change(screen.getByLabelText('history.projectIntro'), { target: { value: 'Updated' } });
    fireEvent.change(screen.getByLabelText('history.filePath'), { target: { value: '/work/new.md' } });
    click('history.saveName');
    await waitFor(() => expect(saved).toHaveBeenCalled());
    expect(apiPatch).toHaveBeenCalledWith('/api/project/p1', { name: 'New', description: 'Updated',
      references: [{ kind: 'file', path: '/work/new.md' }] });
  });

  it('selects a workspace file when the desktop picker is unavailable while editing', async () => {
    const project = { id: 'p1', name: 'Existing', worktree: '/allowed/project' };
    apiGet.mockImplementation(async (url: string) => {
      if (url === '/api/project/workspace-root') return { data: { path: HOME, projectParent: '/allowed' } };
      if (url === '/api/workspace/list') return { data: [{ name: 'brief.md', path: 'brief.md', type: 'file' }] };
      return { data: project };
    });
    apiPost.mockRejectedValue(httpError(403, 'Desktop unavailable'));
    render(<ProjectFolderDialog mode="rename" project={project} onSaved={vi.fn()} onClose={vi.fn()} />);
    fireEvent.click(await screen.findByRole('button', { name: 'history.addFile' }));
    fireEvent.click(await screen.findByRole('button', { name: 'brief.md' }));
    expect(screen.getByLabelText('history.filePath')).toHaveValue(HOME + '/brief.md');
  });

  it('browses from the nearest existing ancestor and changes the path only on confirmation', async () => {
    serveFolders({
      '': homeListing(),
      [HOME + '/projects/AAA']: homeListing({ missing: true }),
      [HOME + '/projects']: homeListing({ path: HOME + '/projects', parent: HOME, entries: [] }),
    });
    apiPost.mockRejectedValue(httpError(403, 'Desktop unavailable'));
    await renderDialog();
    fireEvent.change(nameInput(), { target: { value: 'AAA' } });
    click('history.chooseFolder');
    fireEvent.click(await screen.findByRole('button', { name: 'projects/' }));
    expect(directoryInput()).toHaveValue(HOME + '/projects/AAA');
    await screen.findByText('history.noSubfolders');
    click('history.useFolder');
    expect(directoryInput()).toHaveValue(HOME + '/projects');
  });

  it('preserves the server error and keeps the form open on a failed save', async () => {
    serveFolders({ '': homeListing() });
    apiPost.mockRejectedValue(httpError(400, 'Project directory is outside the allowed roots'));
    const { onSaved } = await renderDialog();
    fireEvent.change(nameInput(), { target: { value: 'AAA' } });
    click('history.createFolder');
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Project directory is outside the allowed roots',
    );
    expect(onSaved).not.toHaveBeenCalled();
  });
});

describe('joinFolderPath', () => {
  it.each([
    ['/home/u', 'AAA', '/home/u/AAA'],
    ['/home/u/', 'AAA', '/home/u/AAA'],
    ['/', 'AAA', '/AAA'],
    ['C:\\Users\\me', 'AAA', 'C:\\Users\\me\\AAA'],
    ['C:\\', 'AAA', 'C:\\AAA'],
    ['\\\\nas\\share\\', 'AAA', '\\\\nas\\share\\AAA'],
  ])('joins %s and %s with the separator the root uses', (root, name, expected) => {
    expect(joinFolderPath(root, name)).toBe(expected);
  });
});
