import { describe, expect, it } from 'vitest';

import { getPreviewKind } from './FilePreview';

const file = (name: string, extra: Record<string, unknown> = {}) => ({ name, path: name, type: 'file' as const, ...extra });

describe('getPreviewKind', () => {
  it('follows the type found in the content over the name', () => {
    expect(getPreviewKind(file('report', { mime_type: 'application/pdf' }))).toBe('pdf');
    expect(getPreviewKind(file('scan.txt', { mime_type: 'image/png' }))).toBe('image');
    expect(getPreviewKind(file('photo.png', { mime_type: 'text/plain', is_text_file: true }))).toBe('text');
    expect(getPreviewKind(file('data', { mime_type: 'application/json', is_text_file: true }))).toBe('json');
    expect(getPreviewKind(file('page', { mime_type: 'text/html', is_text_file: true }))).toBe('html');
    expect(getPreviewKind(file('events', { mime_type: 'application/x-ndjson', is_text_file: true }))).toBe('jsonl');
    expect(getPreviewKind(file('notes.log', { mime_type: 'text/plain; charset=gb18030', is_text_file: true }))).toBe('text');
  });

  it('does not preview binaries whatever they are called', () => {
    expect(getPreviewKind(file('photo.png', { mime_type: 'application/zip' }))).toBe('unsupported');
    expect(getPreviewKind(file('report.pdf', { mime_type: 'application/x-executable' }))).toBe('unsupported');
    expect(getPreviewKind(file('scan.tiff', { mime_type: 'image/tiff' }))).toBe('unsupported');
  });

  it('keeps going by the name when no content type is known', () => {
    expect(getPreviewKind(file('chart.png'))).toBe('image');
    expect(getPreviewKind(file('report.pdf'))).toBe('pdf');
    expect(getPreviewKind(file('notes.md', { is_text_file: true }))).toBe('markdown');
    expect(getPreviewKind(file('rows.jsonl', { is_text_file: true }))).toBe('jsonl');
    expect(getPreviewKind(file('archive.zip'))).toBe('unsupported');
  });
});
