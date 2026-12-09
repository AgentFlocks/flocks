/**
 * Streamed text over /api/event as appends.
 *
 * A streaming text/reasoning `message.part.updated` used to carry the whole
 * text so far every 50 ms (a 30,000-character reply was about 31 MB per open
 * tab). With `text_delta=1` the server sends a part's text whole the first
 * time, after any change that is not a plain append, and in the final event;
 * otherwise it sends `textAppend` (the new characters) and `textBase` (the
 * length of the text this connection already received) without `part.text`.
 *
 * The decoder rebuilds `part.text` so subscribers keep seeing whole texts.
 * It must mirror the server's bookkeeping (flocks/server/routes/event.py,
 * TextDeltaEncoder): the same events touch and remove the same parts, and it
 * keeps at least as many parts as the server does. Use one decoder per
 * EventSource; the server keeps its side per connection.
 */
import type { SSEEvent } from './useSSE';

export const TEXT_DELTA_PARAM = 'text_delta';

/** Must be at least the server's TEXT_DELTA_MAX_PARTS (256). */
const MAX_TRACKED_PARTS = 1024;
const STREAMED_PART_TYPES = new Set(['text', 'reasoning', 'thinking']);

/** Ask /api/event for appends; other streams are left alone. */
export function withTextDelta(url: string): string {
  const [path] = url.split(/[?#]/, 1);
  if (!path.endsWith('/api/event')) return url;
  const hashIndex = url.indexOf('#');
  const base = hashIndex >= 0 ? url.slice(0, hashIndex) : url;
  const hash = hashIndex >= 0 ? url.slice(hashIndex) : '';
  const separator = base.includes('?') ? '&' : '?';
  return `${base}${separator}${TEXT_DELTA_PARAM}=1${hash}`;
}

function isRecord(value: unknown): value is Record<string, any> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function nonEmpty(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0;
}

function partKey(event: SSEEvent): string | null {
  if (event.type !== 'message.part.updated' || !isRecord(event.properties)) return null;
  const part = event.properties.part;
  if (!isRecord(part) || !STREAMED_PART_TYPES.has(part.type)) return null;
  if (!nonEmpty(part.sessionID) || !nonEmpty(part.messageID) || !nonEmpty(part.id)) return null;
  return `${part.sessionID}\u0000${part.messageID}\u0000${part.id}`;
}

/**
 * Returns a function that turns each received event into the one subscribers
 * see, or `null` when an append does not fit what this connection holds (the
 * caller should reconnect and recover; it should not happen).
 */
export function createTextDeltaDecoder(): (event: SSEEvent) => SSEEvent | null {
  const texts = new Map<string, string>();

  const remember = (key: string, text: string) => {
    texts.set(key, text);
    if (texts.size > MAX_TRACKED_PARTS) {
      const oldest = texts.keys().next().value;
      if (oldest !== undefined) texts.delete(oldest);
    }
  };

  return (event) => {
    const key = partKey(event);
    if (key === null) return event;
    const properties = event.properties;
    const part = properties.part;

    if (typeof part.text === 'string') {
      texts.delete(key);
      if (!(isRecord(part.time) && part.time.end)) remember(key, part.text);
      return event;
    }

    const append = properties.textAppend;
    if (typeof append !== 'string') return event;
    const held = texts.get(key);
    if (held === undefined || held.length !== properties.textBase) return null;
    const text = held + append;
    texts.delete(key);
    remember(key, text);
    const rebuilt: Record<string, any> = { ...properties, part: { ...part, text }, delta: append };
    delete rebuilt.textAppend;
    delete rebuilt.textBase;
    return { ...event, properties: rebuilt };
  };
}
