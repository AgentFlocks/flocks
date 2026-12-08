import client from './client';

export async function chooseLocalPath(kind: 'file' | 'folder'): Promise<string> {
  const { data } = await client.post('/api/project/choose-path', { kind }, { timeout: 125000 });
  if (typeof data.path !== 'string') throw new Error(data.error || 'Desktop picker unavailable');
  return data.path;
}
