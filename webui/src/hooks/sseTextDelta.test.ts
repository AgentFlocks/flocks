import { describe, expect, it } from 'vitest';

import { createTextDeltaDecoder, withTextDelta } from './sseTextDelta';

function snapshot(text: string | undefined, extra: Record<string, unknown> = {}, partId = 'part-1') {
  const part: Record<string, unknown> = {
    id: partId,
    messageID: 'message-1',
    sessionID: 'session-1',
    type: 'text',
    time: { start: 1 },
  };
  if (text !== undefined) part.text = text;
  return { type: 'message.part.updated', properties: { part, ...extra } };
}

function append(textAppend: string, textBase: number, partId = 'part-1') {
  return snapshot(undefined, { textAppend, textBase }, partId);
}

describe('withTextDelta', () => {
  it('asks /api/event for appends and leaves other streams alone', () => {
    expect(withTextDelta('/api/event')).toBe('/api/event?text_delta=1');
    expect(withTextDelta('http://127.0.0.1:8000/api/event')).toBe('http://127.0.0.1:8000/api/event?text_delta=1');
    expect(withTextDelta('/api/event?x=1')).toBe('/api/event?x=1&text_delta=1');
    expect(withTextDelta('/public/events')).toBe('/public/events');
    expect(withTextDelta('/api/update/stream')).toBe('/api/update/stream');
  });
});

describe('createTextDeltaDecoder', () => {
  it('rebuilds the whole text from appends', () => {
    const decode = createTextDeltaDecoder();
    const first = snapshot('Hello', { delta: 'Hello' });
    expect(decode(first)).toBe(first);

    const second = decode(append(', wor', 5));
    expect(second?.properties.part.text).toBe('Hello, wor');
    expect(second?.properties.delta).toBe(', wor');
    expect(second?.properties).not.toHaveProperty('textAppend');
    expect(second?.properties).not.toHaveProperty('textBase');

    expect(decode(append('ld', 10))?.properties.part.text).toBe('Hello, world');
  });

  it('counts the base in UTF-16 units, as the server sends it', () => {
    const decode = createTextDeltaDecoder();
    decode(snapshot('😀a'));
    expect(decode(append('b', 3))?.properties.part.text).toBe('😀ab');
    expect(decode(append('😀', 4))?.properties.part.text).toBe('😀ab😀');
    expect(decode(append('c', 6))?.properties.part.text).toBe('😀ab😀c');
  });

  it('replaces on whole snapshots and forgets finished parts', () => {
    const decode = createTextDeltaDecoder();
    decode(snapshot('Answer <to'));
    decode(snapshot('Answer '));
    expect(decode(append('done', 7))?.properties.part.text).toBe('Answer done');

    decode(snapshot('Answer done.', {}, 'part-1'));
    const final = snapshot('Answer done.');
    (final.properties.part as any).time = { start: 1, end: 2 };
    expect(decode(final)).toBe(final);
    // Nothing held for a finished part: an append for it cannot be applied.
    expect(decode(append('!', 12))).toBeNull();
  });

  it('reports an append that does not fit what it holds', () => {
    const decode = createTextDeltaDecoder();
    expect(decode(append('x', 0, 'unknown'))).toBeNull();
    decode(snapshot('abc'));
    expect(decode(append('d', 2))).toBeNull();
  });

  it('keeps parts apart and passes other events through', () => {
    const decode = createTextDeltaDecoder();
    decode(snapshot('one', {}, 'part-1'));
    decode(snapshot('two', {}, 'part-2'));
    expect(decode(append(' more', 3, 'part-2'))?.properties.part.text).toBe('two more');
    expect(decode(append(' too', 3, 'part-1'))?.properties.part.text).toBe('one too');

    const tool = { type: 'message.part.updated', properties: { part: { id: 't', messageID: 'm', sessionID: 's', type: 'tool' } } };
    const other = { type: 'session.updated', properties: { id: 'session-1' } };
    expect(decode(tool)).toBe(tool);
    expect(decode(other)).toBe(other);
  });
});
