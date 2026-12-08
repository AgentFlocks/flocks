import { memo, useState, useEffect, useRef, useCallback, useMemo } from 'react';
import ReactMarkdown from 'react-markdown';
import rehypeHighlight from 'rehype-highlight';
import rehypeKatex from 'rehype-katex';
import rehypeRaw from 'rehype-raw';
import rehypeSanitize, { defaultSchema } from 'rehype-sanitize';
import remarkBreaks from 'remark-breaks';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import 'highlight.js/styles/github-dark.css';
import 'katex/dist/katex.min.css';

const sanitizeSchema = {
  ...defaultSchema,
  strip: [...(defaultSchema.strip || []), 'style'],
};

const BASE_STREAMING_GRAPHEMES_PER_SECOND = 60;
const BACKLOG_RATE_BOOST = 4;
const MAX_STREAMING_GRAPHEMES_PER_SECOND = 360;
const MAX_STREAMING_GRAPHEMES_PER_FRAME = 8;
const MAX_DRAIN_ELAPSED_MS = 50;

function replaceLatexDelimiters(value: string): string {
  return value
    .replace(/\\\[([\s\S]*?)\\\]/g, (_, equation: string) => `$$${equation}$$`)
    .replace(/\\\(([\s\S]*?)\\\)/g, (_, equation: string) => `$${equation}$`);
}

function countRun(value: string, start: number, character: string): number {
  let end = start;
  while (value[end] === character) end += 1;
  return end - start;
}

function findFenceEnd(
  value: string,
  contentStart: number,
  marker: string,
  minimumLength: number,
): number {
  let lineStart = contentStart;

  while (lineStart < value.length) {
    let markerStart = lineStart;
    while (markerStart < lineStart + 3 && value[markerStart] === ' ') markerStart += 1;

    if (value[markerStart] === marker) {
      const markerLength = countRun(value, markerStart, marker);
      const lineEnd = value.indexOf('\n', markerStart + markerLength);
      const suffixEnd = lineEnd === -1 ? value.length : lineEnd;
      const suffix = value.slice(markerStart + markerLength, suffixEnd);

      if (markerLength >= minimumLength && /^[\t ]*\r?$/.test(suffix)) {
        return lineEnd === -1 ? value.length : lineEnd + 1;
      }
    }

    const nextLine = value.indexOf('\n', lineStart);
    if (nextLine === -1) return value.length;
    lineStart = nextLine + 1;
  }

  return value.length;
}

/** Convert model-style LaTeX delimiters without touching Markdown code. */
export function normalizeLatexDelimiters(value: string): string {
  let output = '';
  let plainStart = 0;
  let index = 0;

  while (index < value.length) {
    const isLineStart = index === 0 || value[index - 1] === '\n';

    if (isLineStart) {
      let markerStart = index;
      while (markerStart < index + 3 && value[markerStart] === ' ') markerStart += 1;
      const marker = value[markerStart];

      if (marker === '`' || marker === '~') {
        const markerLength = countRun(value, markerStart, marker);
        if (markerLength >= 3) {
          const openingLineEnd = value.indexOf('\n', markerStart + markerLength);
          const codeEnd = openingLineEnd === -1
            ? value.length
            : findFenceEnd(value, openingLineEnd + 1, marker, markerLength);
          output += replaceLatexDelimiters(value.slice(plainStart, index));
          output += value.slice(index, codeEnd);
          index = codeEnd;
          plainStart = codeEnd;
          continue;
        }
      }
    }

    if (value[index] === '`') {
      const markerLength = countRun(value, index, '`');
      let closingStart = index + markerLength;

      while (closingStart < value.length) {
        closingStart = value.indexOf('`', closingStart);
        if (closingStart === -1) break;
        const closingLength = countRun(value, closingStart, '`');
        if (closingLength === markerLength) break;
        closingStart += closingLength;
      }

      if (closingStart !== -1) {
        const codeEnd = closingStart + markerLength;
        output += replaceLatexDelimiters(value.slice(plainStart, index));
        output += value.slice(index, codeEnd);
        index = codeEnd;
        plainStart = codeEnd;
        continue;
      }
    }

    index += 1;
  }

  return output + replaceLatexDelimiters(value.slice(plainStart));
}

interface SegmentData {
  segment: string;
}

interface GraphemeSegmenter {
  segment(input: string): Iterable<SegmentData>;
}

type GraphemeSegmenterConstructor = new (
  locales?: string | string[],
  options?: { granularity: 'grapheme' },
) => GraphemeSegmenter;

const Segmenter = (Intl as typeof Intl & { Segmenter?: GraphemeSegmenterConstructor }).Segmenter;
const graphemeSegmenter = Segmenter
  ? new Segmenter(undefined, { granularity: 'grapheme' })
  : null;

const MARK_PATTERN = /\p{Mark}/u;

/** Narrow fallback for engines that predate Intl.Segmenter. */
export function fallbackSplitStreamingGraphemes(value: string): string[] {
  const clusters: string[] = [];
  let cluster = '';
  let regionalIndicatorCount = 0;

  for (const codePoint of Array.from(value)) {
    const code = codePoint.codePointAt(0) ?? 0;
    const isRegionalIndicator = code >= 0x1f1e6 && code <= 0x1f1ff;
    const isEmojiModifier = code >= 0x1f3fb && code <= 0x1f3ff;
    const isVariationSelector = (
      (code >= 0xfe00 && code <= 0xfe0f)
      || (code >= 0xe0100 && code <= 0xe01ef)
    );
    const isEmojiTag = code >= 0xe0020 && code <= 0xe007f;
    const isJoiner = code === 0x200d;
    const joinsPrevious = (
      MARK_PATTERN.test(codePoint)
      || isEmojiModifier
      || isVariationSelector
      || isEmojiTag
      || isJoiner
      || cluster.endsWith('\u200d')
      || (isRegionalIndicator && regionalIndicatorCount === 1)
    );

    if (!cluster || joinsPrevious) {
      cluster += codePoint;
    } else {
      clusters.push(cluster);
      cluster = codePoint;
    }

    if (isRegionalIndicator) {
      regionalIndicatorCount = joinsPrevious ? regionalIndicatorCount + 1 : 1;
    } else if (!isVariationSelector && !isEmojiModifier && !MARK_PATTERN.test(codePoint)) {
      regionalIndicatorCount = 0;
    }
  }

  if (cluster) clusters.push(cluster);
  return clusters;
}

export function splitStreamingGraphemes(value: string): string[] {
  if (!graphemeSegmenter) return fallbackSplitStreamingGraphemes(value);
  return Array.from(graphemeSegmenter.segment(value), ({ segment }) => segment);
}

interface DrainBudget {
  count: number;
  credit: number;
}

/**
 * Convert elapsed time into a bounded render budget. A small backlog keeps a
 * natural typewriter cadence; a growing backlog raises the target rate so the
 * UI catches up without dumping an entire model chunk in one paint.
 */
export function getStreamingDrainBudget(
  backlogLength: number,
  elapsedMs: number,
  credit: number,
  firstFrame: boolean,
): DrainBudget {
  if (backlogLength <= 0) return { count: 0, credit: 0 };
  if (firstFrame) return { count: 1, credit: 0 };

  const boundedElapsedMs = Math.max(0, Math.min(MAX_DRAIN_ELAPSED_MS, elapsedMs));
  const targetRate = Math.min(
    MAX_STREAMING_GRAPHEMES_PER_SECOND,
    BASE_STREAMING_GRAPHEMES_PER_SECOND
      + Math.max(0, backlogLength - 1) * BACKLOG_RATE_BOOST,
  );
  const availableCredit = credit + targetRate * boundedElapsedMs / 1000;
  const count = Math.min(
    backlogLength,
    MAX_STREAMING_GRAPHEMES_PER_FRAME,
    Math.floor(availableCredit),
  );
  // Preserve only fractional credit. Integer work rejected by the per-frame
  // cap must not become a multi-frame burst after a long main-thread stall.
  return { count, credit: availableCredit - Math.floor(availableCredit) };
}

/**
 * Smooths streamed content by queueing appended text and draining it across
 * animation frames. The previous implementation collapsed all updates that
 * arrived before the next rAF into a single "jump to latest" repaint, which
 * caused visible bursts after a brief main-thread stall.
 */
export function useStreamingContent(content: string, isStreaming: boolean): string {
  const [displayContent, setDisplayContent] = useState(content);
  const pendingRafRef = useRef<number | null>(null);
  const incomingContentRef = useRef(content);
  const displayedContentRef = useRef(content);
  const queuedGraphemesRef = useRef<string[]>([]);
  const isStreamingRef = useRef(isStreaming);
  const lastDrainTimeRef = useRef<number | null>(null);
  const drainCreditRef = useRef(0);

  const scheduleDrain = useCallback((drainQueue: (time: number) => void) => {
    if (pendingRafRef.current !== null) return;
    pendingRafRef.current = requestAnimationFrame(drainQueue);
  }, []);

  const drainQueue = useCallback((time: number) => {
    pendingRafRef.current = null;

    if (queuedGraphemesRef.current.length === 0) {
      lastDrainTimeRef.current = null;
      drainCreditRef.current = 0;
      return;
    }

    const previousDrainTime = lastDrainTimeRef.current;
    const budget = getStreamingDrainBudget(
      queuedGraphemesRef.current.length,
      previousDrainTime === null ? 0 : time - previousDrainTime,
      drainCreditRef.current,
      previousDrainTime === null,
    );
    lastDrainTimeRef.current = time;
    drainCreditRef.current = budget.credit;

    if (budget.count > 0) {
      const nextChunk = queuedGraphemesRef.current.splice(0, budget.count).join('');
      displayedContentRef.current += nextChunk;
      setDisplayContent(displayedContentRef.current);
    }

    if (queuedGraphemesRef.current.length > 0 && isStreamingRef.current) {
      scheduleDrain(drainQueue);
    } else {
      lastDrainTimeRef.current = null;
      drainCreditRef.current = 0;
    }
  }, [scheduleDrain]);

  useEffect(() => {
    isStreamingRef.current = isStreaming;

    if (!isStreaming) {
      // Streaming done: cancel any pending frame and apply final content immediately
      if (pendingRafRef.current !== null) {
        cancelAnimationFrame(pendingRafRef.current);
        pendingRafRef.current = null;
      }
      queuedGraphemesRef.current = [];
      lastDrainTimeRef.current = null;
      drainCreditRef.current = 0;
      incomingContentRef.current = content;
      displayedContentRef.current = content;
      setDisplayContent(content);
      return;
    }

    const previousIncoming = incomingContentRef.current;
    incomingContentRef.current = content;

    if (!content.startsWith(previousIncoming)) {
      // Content replaced or rewound: reset immediately to preserve correctness.
      queuedGraphemesRef.current = [];
      lastDrainTimeRef.current = null;
      drainCreditRef.current = 0;
      displayedContentRef.current = content;
      setDisplayContent(content);
      return;
    }

    const delta = content.slice(previousIncoming.length);
    if (!delta) return;

    // The last queued grapheme may be completed by the next SSE delta (for
    // example 👍 + 🏽 or an emoji ZWJ sequence). Re-segment the unpainted tail
    // together with the new text before it reaches the screen.
    const queuedTail = queuedGraphemesRef.current.pop() ?? '';
    queuedGraphemesRef.current.push(...splitStreamingGraphemes(queuedTail + delta));
    scheduleDrain(drainQueue);
  }, [content, isStreaming, drainQueue, scheduleDrain]);

  // Cancel any pending rAF on unmount
  useEffect(
    () => () => {
      if (pendingRafRef.current !== null) {
        cancelAnimationFrame(pendingRafRef.current);
      }
    },
    [],
  );

  // Completion must win in the same paint as the finish event. The effect
  // above still clears queued work, but rendering does not wait for it.
  return isStreaming ? displayContent : content;
}

export interface SettledMarkdown {
  /** Top-level blocks that text appended later can no longer change. */
  settled: { start: number; text: string }[];
  /** The rest, still being written. */
  tail: string;
}

const LIST_ITEM = /^ {0,3}(?:[-+*]|\d{1,9}[.)])(?:[ \t]|$)/;
/** A line still being written that may turn out to be a list item. */
const LIST_ITEM_PREFIX = /^(?:[-+*]|\d{1,9}[.)]?)$/;
const FENCE_OPEN = /^ {0,3}(`{3,}|~{3,})/;
const MATH_OPEN = /^ {0,3}(\${2,})[^$]*$/;
const HTML_START = /^ {0,3}<[A-Za-z/!?]/;
/** An HTML tag or comment opened anywhere in a line (autolinks do not match). */
const HTML_OPEN = /<!--|<([A-Za-z][A-Za-z0-9-]*)(?=[\s/>]|$)/g;
/**
 * A link reference or footnote definition (`[ref]: url`, `[^1]: note`), also
 * inside a quote or a list: it serves blocks before it as well as after. Its
 * label may wrap onto following lines, but not past a blank one, and holds
 * at most 999 characters, as in CommonMark.
 */
const DEFINITION = /^[\t ]*(?:(?:>|[-+*]|\d{1,9}[.)])[\t ]*)*\[(?:[^\]\\\n]|\\.|\n(?![\t ]*(?:>[\t ]*)*\r?(?:\n|$))){1,999}\]:/m;
/** Elements that cannot wrap what follows. */
const VOID_ELEMENTS = new Set([
  'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'source', 'track', 'wbr',
]);

function isBlankLine(line: string): boolean {
  return /^[\t ]*\r?$/.test(line);
}

/** ASCII punctuation: a backslash before it makes it plain text. */
const ESCAPABLE = /[!-/:-@[-`{-~]/;

/** Where a run of exactly `length` backticks starts at or after `from`, or -1. */
function closingRun(line: string, from: number, length: number): number {
  let at = line.indexOf('`', from);
  while (at !== -1) {
    let end = at;
    while (line[end] === '`') end += 1;
    if (end - at === length) return at;
    at = line.indexOf('`', end);
  }
  return -1;
}

/**
 * What stands in for a code span or an escape: not a tag-name character and
 * not whitespace, `/` or `>`, so it never completes a tag the text before it
 * started (a space would turn \(x<y\) into `<y ` and read as an open tag).
 */
const LITERAL_MARK = '_';

/**
 * The line with its code spans and backslash escapes replaced by LITERAL_MARK:
 * a tag shown as `<details>` or written \<details> is text and opens nothing.
 * Backticks that nothing on this line closes stay, so a tag after them still
 * counts.
 */
function withoutLiterals(line: string): string {
  let out = '';
  let i = 0;
  while (i < line.length) {
    if (line[i] === '\\' && ESCAPABLE.test(line[i + 1] ?? '')) {
      out += LITERAL_MARK;
      i += 2;
    } else if (line[i] === '`') {
      let end = i;
      while (line[end] === '`') end += 1;
      const close = closingRun(line, end, end - i);
      if (close === -1) {
        out += line.slice(i, end);
        i = end;
      } else {
        out += LITERAL_MARK;
        i = close + (end - i);
      }
    } else {
      out += line[i];
      i += 1;
    }
  }
  return out;
}

/** Whether raw HTML in this line may wrap the blocks after it. */
function opensHtml(line: string): boolean {
  if (HTML_START.test(line)) return true;
  if (!line.includes('<')) return false;
  const text = line.includes('`') || line.includes('\\') ? withoutLiterals(line) : line;
  for (const match of text.matchAll(HTML_OPEN)) {
    if (match[1] === undefined || !VOID_ELEMENTS.has(match[1].toLowerCase())) return true;
  }
  return false;
}

/**
 * Split streamed Markdown where a new top-level block starts: after a blank
 * line, at a line that is not indented (so not a continuation). Conservative
 * on purpose, because each piece is parsed on its own while streaming:
 * never inside fenced code or a math block, never between items of one list,
 * nothing after raw HTML (it can wrap what follows), and not at all once a
 * link or footnote definition appears (a block parsed without it showed
 * `[文档][ref]` as text). The finished message is rendered whole again, so a
 * coarser split only costs speed.
 */
export function splitSettledMarkdown(value: string): SettledMarkdown {
  if (DEFINITION.test(value)) return { settled: [], tail: value };
  const settled: { start: number; text: string }[] = [];
  let blockStart = 0;
  let blockHasContent = false;
  let blockHasListItem = false;
  let previousBlank = false;
  let fence: { marker: string; length: number } | null = null;
  let mathLength = 0;
  let bracketMath = false;
  let lineStart = 0;

  while (lineStart < value.length) {
    const lineEnd = value.indexOf('\n', lineStart);
    if (lineEnd === -1) {
      // The line still being written can only tell where its own block starts.
      const line = value.slice(lineStart).replace(/\r$/, '');
      const insideBlock = fence !== null || mathLength > 0 || bracketMath;
      const mayBeListItem = LIST_ITEM.test(line) || LIST_ITEM_PREFIX.test(line);
      if (
        !insideBlock
        && previousBlank
        && blockHasContent
        && line[0] !== ' '
        && line[0] !== '\t'
        && !(mayBeListItem && blockHasListItem)
      ) {
        settled.push({ start: blockStart, text: value.slice(blockStart, lineStart) });
        blockStart = lineStart;
      }
      break;
    }
    const line = value.slice(lineStart, lineEnd).replace(/\r$/, '');
    const nextLine = lineEnd + 1;

    if (fence) {
      const close = FENCE_OPEN.exec(line);
      if (
        close
        && close[1][0] === fence.marker
        && close[1].length >= fence.length
        && isBlankLine(line.slice(close[0].length))
      ) {
        fence = null;
      }
    } else if (mathLength > 0) {
      const close = /^ {0,3}(\${2,})[\t ]*\r?$/.exec(line);
      if (close && close[1].length >= mathLength) mathLength = 0;
    } else if (bracketMath) {
      if (line.includes('\\]')) bracketMath = false;
    } else if (isBlankLine(line)) {
      previousBlank = true;
    } else {
      const indented = line[0] === ' ' || line[0] === '\t';
      const listItem = LIST_ITEM.test(line);
      if (previousBlank && blockHasContent && !indented && !(listItem && blockHasListItem)) {
        settled.push({ start: blockStart, text: value.slice(blockStart, lineStart) });
        blockStart = lineStart;
        blockHasListItem = false;
      }
      previousBlank = false;
      blockHasContent = true;
      if (listItem) blockHasListItem = true;
      if (opensHtml(line)) break;

      const fenceOpen = FENCE_OPEN.exec(line);
      const mathOpen = MATH_OPEN.exec(line);
      if (fenceOpen) {
        fence = { marker: fenceOpen[1][0], length: fenceOpen[1].length };
      } else if (mathOpen) {
        mathLength = mathOpen[1].length;
      } else if (/^ {0,3}\\\[/.test(line) && !line.includes('\\]')) {
        bracketMath = true;
      }
    }
    lineStart = nextLine;
  }

  return { settled, tail: value.slice(blockStart) };
}

export interface StreamingMarkdownProps {
  /** Full accumulated text content to render */
  content: string;
  /** When true, content updates are throttled to one per animation frame */
  isStreaming: boolean;
}

const REMARK_PLUGINS = [remarkGfm, remarkBreaks, remarkMath];
const REHYPE_PLUGINS = [
  rehypeRaw,
  [rehypeSanitize, sanitizeSchema],
  rehypeKatex,
  [rehypeHighlight, { detect: false, ignoreMissing: true }],
] as NonNullable<Parameters<typeof ReactMarkdown>[0]['rehypePlugins']>;
const MARKDOWN_COMPONENTS: NonNullable<Parameters<typeof ReactMarkdown>[0]['components']> = {
  table({ children, node: _node, ...props }) {
    return <div className="chat-table-scroll" tabIndex={0}><table {...props}>{children}</table></div>;
  },
  code({ className, children, ...props }) {
    // Detect block-level code (fenced code block):
    // 1. Has a language-* class (explicit language tag)
    // 2. Has the hljs class (added by rehype-highlight)
    // 3. Children end with \n (react-markdown appends trailing newline for blocks)
    const isBlock =
      /language-/.test(className || '') ||
      /\bhljs\b/.test(className || '') ||
      String(children ?? '').endsWith('\n');
    if (!isBlock) {
      return (
        <code
          className="chat-inline-code"
          {...props}
        >
          {children}
        </code>
      );
    }
    return (
      <code className={className} {...props}>
        {children}
      </code>
    );
  },
};
const PROSE_CLASS = 'prose chat-prose w-full min-w-0 max-w-full';

/** One parse of `content`; memoized, so a settled block is parsed once. */
const MarkdownBlock = memo(function MarkdownBlock({ content }: { content: string }) {
  return (
    <ReactMarkdown
      remarkPlugins={REMARK_PLUGINS}
      rehypePlugins={REHYPE_PLUGINS}
      components={MARKDOWN_COMPONENTS}
    >
      {normalizeLatexDelimiters(content)}
    </ReactMarkdown>
  );
});

/**
 * Renders Markdown at all times (no plain-text fallback during streaming).
 * Content updates are throttled via requestAnimationFrame while streaming.
 * While streaming, finished top-level blocks are parsed once and only the
 * block being written is parsed again each frame: parsing the whole reply
 * every frame kept the page busy for most of a long reply. All blocks share
 * one container, so spacing is the same as for the whole document.
 */
const MarkdownContent = memo(function MarkdownContent({ content }: { content: string }) {
  return (
    <div className={PROSE_CLASS}>
      <MarkdownBlock content={content} />
    </div>
  );
});

export function StreamingMarkdown({ content, isStreaming }: StreamingMarkdownProps) {
  const displayContent = useStreamingContent(content, isStreaming);
  const blocks = useMemo(
    () => (isStreaming ? splitSettledMarkdown(displayContent) : null),
    [displayContent, isStreaming],
  );
  if (!blocks) return <MarkdownContent content={displayContent} />;
  return (
    <div className={PROSE_CLASS}>
      {blocks.settled.map((block) => <MarkdownBlock key={block.start} content={block.text} />)}
      <MarkdownBlock key="tail" content={blocks.tail} />
    </div>
  );
}
