import client from './client';
import type { SessionContextRootPage } from './session';

interface FileEntry {
  name: string;
  type: 'file' | 'directory';
  ignored: boolean;
}

function childPath(root: string, relative: string) {
  const separator = root.includes('\\') ? '\\' : '/';
  return relative ? root.replace(/[\\/]+$/, '') + separator + relative.split('/').join(separator) : root;
}

export async function listProjectFolder(root: string, relative: string, signal: AbortSignal): Promise<SessionContextRootPage> {
  const { data } = await client.get<FileEntry[]>('/api/file/list', { params: { path: childPath(root, relative) }, signal });
  const items = data.filter(entry => !entry.ignored).map(({ name, type }) => ({
    name, type, path: relative ? relative + '/' + name : name,
    isTextFile: type === 'file' && /\.(?:txt|md|markdown|jsonl?|csv|ya?ml|xml|html?|css|[jt]sx?|py|sh|log|toml|ini|sql)$/i.test(name),
  })).sort((a, b) => Number(b.type === 'directory') - Number(a.type === 'directory') || a.name.localeCompare(b.name));
  return {items, hasMore: false, nextOffset: null};
}

export async function readProjectFile(root: string, path: string, signal: AbortSignal) {
  const { data } = await client.get('/api/file/content', { params: { path: childPath(root, path) }, signal });
  return { content: data.encoding === 'base64' ? null : data.content, truncated: false, previewLimitBytes: null };
}

export function projectFileUrl(root: string, path: string) {
  return (client.defaults.baseURL ?? '') + '/api/file/download?path=' + encodeURIComponent(childPath(root, path));
}
