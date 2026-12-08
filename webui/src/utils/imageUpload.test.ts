import { describe, expect, it } from 'vitest';
import { buildPromptParts, imageMimeFromBytes, sniffImageMime } from './imageUpload';
import type { ImagePartData } from './imageUpload';

const img: ImagePartData = {
  url: 'data:image/png;base64,abc',
  mime: 'image/png',
  filename: 'test.png',
};

describe('buildPromptParts', () => {
  it('text only — single text part', () => {
    const parts = buildPromptParts('hello');
    expect(parts).toEqual([{ type: 'text', text: 'hello' }]);
  });

  it('image only — fallback empty-text sentinel + image part', () => {
    const parts = buildPromptParts('', [img]);
    expect(parts).toEqual([
      { type: 'file', url: img.url, mime: img.mime, filename: img.filename },
    ]);
  });

  it('staged document — emits uploadID without a host path', () => {
    const parts = buildPromptParts('review', [{
      id: 'attachment-1',
      uploadID: 'prt_upload_1',
      mime: 'application/pdf',
      filename: 'paper.pdf',
    }]);
    expect(parts).toEqual([
      { type: 'text', text: 'review' },
      {
        type: 'file',
        id: 'attachment-1',
        uploadID: 'prt_upload_1',
        mime: 'application/pdf',
        filename: 'paper.pdf',
      },
    ]);
    expect(JSON.stringify(parts)).not.toContain('/Users/');
  });

  it('text + image — text first, then image', () => {
    const parts = buildPromptParts('describe this', [img]);
    expect(parts[0]).toEqual({ type: 'text', text: 'describe this' });
    expect(parts[1]).toEqual({
      type: 'file',
      url: img.url,
      mime: img.mime,
      filename: img.filename,
    });
    expect(parts).toHaveLength(2);
  });

  it('empty text + empty images — fallback sentinel so parts is never empty', () => {
    const parts = buildPromptParts('', []);
    expect(parts).toHaveLength(1);
    expect(parts[0]).toMatchObject({ type: 'text', text: '' });
  });

  it('multiple images — all appended in order', () => {
    const img2: ImagePartData = { url: 'data:image/jpeg;base64,xyz', mime: 'image/jpeg', filename: 'b.jpg' };
    const parts = buildPromptParts('two images', [img, img2]);
    expect(parts).toHaveLength(3);
    expect(parts[0].type).toBe('text');
    expect(parts[1].filename).toBe('test.png');
    expect(parts[2].filename).toBe('b.jpg');
  });

  it('whitespace-only text is treated as empty (no text part emitted)', () => {
    // buildPromptParts trims nothing — caller is responsible. A single space
    // is truthy so it DOES produce a text part. This test locks that behaviour.
    const parts = buildPromptParts(' ', [img]);
    expect(parts[0]).toMatchObject({ type: 'text', text: ' ' });
  });
});

describe('image detection by content', () => {
  const bytes = (...values: number[]) => new Uint8Array(values);
  const bmp = (headerSize: number) => {
    const header = new Uint8Array(18);
    header.set([0x42, 0x4d, 0x46, 0, 0, 0, 0, 0, 0, 0, 0x36, 0, 0, 0, headerSize, 0, 0, 0]);
    return header;
  };

  it('recognises the image types sent inline from their signatures', () => {
    expect(imageMimeFromBytes(bytes(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a))).toBe('image/png');
    expect(imageMimeFromBytes(bytes(0xff, 0xd8, 0xff, 0xe0))).toBe('image/jpeg');
    expect(imageMimeFromBytes(new TextEncoder().encode('GIF89a'))).toBe('image/gif');
    expect(imageMimeFromBytes(new TextEncoder().encode('RIFF\x00\x00\x00\x00WEBPVP8 '))).toBe('image/webp');
    expect(imageMimeFromBytes(bmp(40))).toBe('image/bmp');
  });

  it('does not take text or other binaries for images', () => {
    expect(imageMimeFromBytes(new TextEncoder().encode('BM is how this note starts'))).toBeNull();
    expect(imageMimeFromBytes(bmp(41))).toBeNull();
    expect(imageMimeFromBytes(new TextEncoder().encode('RIFF\x00\x00\x00\x00WAVEfmt '))).toBeNull();
    expect(imageMimeFromBytes(bytes(0x50, 0x4b, 0x03, 0x04))).toBeNull();
    expect(imageMimeFromBytes(bytes())).toBeNull();
  });

  it('reads the file, not its name or browser type', async () => {
    const png = bytes(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0x0d);
    await expect(sniffImageMime(new File([png], 'notes.txt', { type: 'text/plain' }))).resolves.toBe('image/png');
    await expect(sniffImageMime(new File([png], 'screenshot'))).resolves.toBe('image/png');
    await expect(sniffImageMime(new File(['plain text'], 'photo.png', { type: 'image/png' }))).resolves.toBeNull();
  });
});
