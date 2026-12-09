import { act, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { StreamingMarkdown, splitSettledMarkdown } from './StreamingMarkdown';

const parsed: string[] = [];

vi.mock('react-markdown', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-markdown')>();
  const Real = actual.default;
  function CountingMarkdown(props: Parameters<typeof Real>[0]) {
    parsed.push(String(props.children));
    return <Real {...props} />;
  }
  return { ...actual, default: CountingMarkdown };
});

type RafCallback = (time: number) => void;
let rafQueue = new Map<number, RafCallback>();
let rafId = 0;
let rafTime = 0;

function flushFrames(count: number) {
  for (let i = 0; i < count; i += 1) {
    rafTime += 1000 / 60;
    const pending = [...rafQueue.values()];
    rafQueue.clear();
    act(() => pending.forEach((cb) => cb(rafTime)));
  }
}

function settledTexts(value: string) {
  return splitSettledMarkdown(value).settled.map((block) => block.text);
}

describe('splitSettledMarkdown', () => {
  it('settles paragraphs once the next block starts', () => {
    const value = 'First.\n\nSecond.\n\nThird is still';
    expect(settledTexts(value)).toEqual(['First.\n\n', 'Second.\n\n']);
    expect(splitSettledMarkdown(value).tail).toBe('Third is still');
  });

  it('settles a block as soon as the next one has visibly started', () => {
    expect(settledTexts('First.\n\n')).toEqual([]);
    expect(settledTexts('First.\n\nS')).toEqual(['First.\n\n']);
    // An indented line may continue the block; a list marker may continue the list.
    expect(settledTexts('First.\n\n ')).toEqual([]);
    expect(settledTexts('- a\n\n-')).toEqual([]);
    expect(settledTexts('- a\n\n1')).toEqual([]);
    expect(settledTexts('- a\n\n1.5 was the result')).toEqual(['- a\n\n']);
    expect(settledTexts('Intro\n\n-')).toEqual(['Intro\n\n']);
  });

  it('never splits inside fenced code or math', () => {
    expect(settledTexts('```py\na = 1\n\nb = 2\n')).toEqual([]);
    expect(settledTexts('```py\na = 1\n\nb = 2\n```\n\nAfter\n')).toEqual(['```py\na = 1\n\nb = 2\n```\n\n']);
    expect(settledTexts('~~~~\n```\n\nstill code\n~~~~\n\nAfter\n')).toEqual(['~~~~\n```\n\nstill code\n~~~~\n\n']);
    expect(settledTexts('$$\na\n\nb\n$$\n\nAfter\n')).toEqual(['$$\na\n\nb\n$$\n\n']);
    expect(settledTexts('\\[\na\n\nb\n\\]\n\nAfter\n')).toEqual(['\\[\na\n\nb\n\\]\n\n']);
  });

  it('keeps the items of one list together and continuations with their item', () => {
    expect(settledTexts('- a\n\n- b\n\n1. c\n\nAfter\n')).toEqual(['- a\n\n- b\n\n1. c\n\n']);
    expect(settledTexts('Intro\n\n- a\n\n  more of a\n\nAfter\n')).toEqual(['Intro\n\n', '- a\n\n  more of a\n\n']);
  });

  it('stops at raw HTML, which can wrap what follows', () => {
    expect(settledTexts('Intro\n\n<details>\n\ninside\n\n</details>\n\nAfter\n')).toEqual(['Intro\n\n']);
    // Opened after text on the same line, it still wraps the next paragraphs.
    expect(settledTexts('Intro\n\nSee <details>\n\ninside\n\n</details>\n\nAfter\n')).toEqual(['Intro\n\n']);
    // Void elements and autolinks wrap nothing.
    expect(settledTexts('a<br>b\n\nc <https://x.io>\n\nAfter\n')).toEqual(['a<br>b\n\n', 'c <https://x.io>\n\n']);
  });

  it('reads tags shown as code or escaped as text, not as HTML', () => {
    expect(settledTexts('Use `<details>` here.\n\nNext\n\nAfter\n')).toEqual(['Use `<details>` here.\n\n', 'Next\n\n']);
    expect(settledTexts('Comments: ``<!-- x -->``.\n\nNext\n\nAfter\n')).toEqual(['Comments: ``<!-- x -->``.\n\n', 'Next\n\n']);
    expect(settledTexts('Write \\<details> to show it.\n\nNext\n\nAfter\n')).toEqual(['Write \\<details> to show it.\n\n', 'Next\n\n']);
    // An escaped backslash leaves the tag real; so does a backtick nothing closes.
    expect(settledTexts('Intro\n\nPath \\\\<details>\n\ninside\n\nAfter\n')).toEqual(['Intro\n\n']);
    expect(settledTexts('Intro\n\nA ` then <details>\n\ninside\n\nAfter\n')).toEqual(['Intro\n\n']);
    expect(settledTexts('Intro\n\n``a` <details>\n\ninside\n\nAfter\n')).toEqual(['Intro\n\n']);
    // What is taken out must not make the text before it look like a tag.
    expect(settledTexts('Where \\(x<y\\) holds.\n\nNext\n\nAfter\n')).toEqual(['Where \\(x<y\\) holds.\n\n', 'Next\n\n']);
    expect(settledTexts('Write <details\\> as text.\n\nNext\n\nAfter\n')).toEqual(['Write <details\\> as text.\n\n', 'Next\n\n']);
    expect(settledTexts('A <b`c`> is no tag.\n\nNext\n\nAfter\n')).toEqual(['A <b`c`> is no tag.\n\n', 'Next\n\n']);
  });

  it('keeps a reply whole while it has link or footnote definitions', () => {
    // A definition applies to the whole document: the block using it must be parsed with it.
    expect(settledTexts('See [the doc][ref].\n\nMore text.\n\n[ref]: https://example.com/doc\n\nAfter\n')).toEqual([]);
    expect(settledTexts('A claim[^1].\n\nMore text.\n\n[^1]: The source.\n\nAfter\n')).toEqual([]);
    // The definition line is still being written.
    expect(settledTexts('See [the doc][ref].\n\nMore text.\n\n[ref]: https://exa')).toEqual([]);
    // Brackets that define nothing still let the reply settle.
    expect(settledTexts('Use [x] and [a][b] here.\n\nNext\n\nAfter\n')).toEqual(['Use [x] and [a][b] here.\n\n', 'Next\n\n']);
  });

  it('reads CRLF lines like LF lines', () => {
    expect(settledTexts('1. First\r\n\r\n2.\r\n\r\nAfter\r\n')).toEqual(['1. First\r\n\r\n2.\r\n\r\n']);
    expect(settledTexts('- a\r\n\r\n-')).toEqual([]);
  });

  it('loses nothing', () => {
    const value = '# T\n\npara\n\n- x\n- y\n\n```\ncode\n\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nend';
    const { settled, tail } = splitSettledMarkdown(value);
    expect(settled.map((block) => block.text).join('') + tail).toBe(value);
    settled.forEach((block) => expect(value.startsWith(block.text, block.start)).toBe(true));
  });
});

describe('StreamingMarkdown while streaming', () => {
  beforeEach(() => {
    parsed.length = 0;
    rafQueue = new Map();
    rafId = 0;
    rafTime = 0;
    vi.stubGlobal('requestAnimationFrame', (cb: RafCallback) => {
      rafId += 1;
      rafQueue.set(rafId, cb);
      return rafId;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => rafQueue.delete(id));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders the same document as the finished message', () => {
    const doc = [
      '# Report',
      '',
      'Intro with **bold**, `code` and $x^2$.',
      '',
      '## Steps',
      '',
      '1. one',
      '2. two',
      '',
      '- loose a',
      '',
      '- loose b',
      '',
      '> quoted',
      '',
      '```python',
      'def f():',
      '',
      '    return 1',
      '```',
      '',
      '| col | n |',
      '|-----|---|',
      '| a   | 1 |',
      '',
      '$$',
      'y = mx + b',
      '$$',
      '',
      '---',
      '',
      'Closing line',
      'with a break.',
    ].join('\n');
    const squash = (html: string) => html.replace(/>\s+</g, '><');

    const streaming = render(<StreamingMarkdown content={doc} isStreaming />);
    const finished = render(<StreamingMarkdown content={doc} isStreaming={false} />);

    expect(splitSettledMarkdown(doc).settled.length).toBeGreaterThan(5);
    expect(squash(streaming.container.innerHTML)).toBe(squash(finished.container.innerHTML));
  });

  it.each([
    ['an HTML container opened after text', 'Intro\n\nSee <details>\n\nBody inside.\n\n</details>\n\nAfter'],
    ['a CRLF list with an empty item', 'Intro\r\n\r\n1. First\r\n\r\n2.\r\n\r\nAfter'],
    ['a tag shown as code', 'Use `<details>` and \\<b>.\n\nBody.\n\nAfter'],
    ['inline math with a less-than sign', 'Where \\(x<y\\) holds.\n\nBody.\n\nAfter'],
    ['a reference link defined in a later paragraph', 'See [文档][ref].\n\nBody.\n\n[ref]: https://example.com/doc\n\nAfter'],
    ['a footnote defined in a later paragraph', 'A claim[^1].\n\nBody.\n\n[^1]: The source.\n\nAfter'],
  ])('renders %s the same as the finished message', (_name, doc) => {
    const squash = (html: string) => html.replace(/>\s+</g, '><');

    const streaming = render(<StreamingMarkdown content={doc} isStreaming />);
    const finished = render(<StreamingMarkdown content={doc} isStreaming={false} />);

    expect(squash(streaming.container.innerHTML)).toBe(squash(finished.container.innerHTML));
  });

  it('shows a reference link as a link once its definition streams in', () => {
    const doc = 'See [文档][ref].\n\nBody.\n\n[ref]: https://example.com/doc\n';
    const { container } = render(<StreamingMarkdown content={doc} isStreaming />);

    const link = container.querySelector('a');
    expect(link?.getAttribute('href')).toBe('https://example.com/doc');
    expect(link?.textContent).toBe('文档');
    expect(container.textContent).not.toContain('[文档][ref]');
  });

  it.each([
    ['a paragraph (LF)', '[deployment\nguide]: https://example.com/doc\n'],
    ['a paragraph (CRLF)', '[deployment\r\nguide]: https://example.com/doc\r\n'],
    ['a quote', '> [deployment\n> guide]: https://example.com/doc\n'],
    ['a list item', '- [deployment\n  guide]: https://example.com/doc\n'],
  ])('shows the link while streaming when its definition label wraps inside %s', (_name, definition) => {
    const doc = `See [the docs][deployment guide].\n\nBody.\n\n${definition}`;
    expect(splitSettledMarkdown(doc).settled).toEqual([]);
    const { container } = render(<StreamingMarkdown content={doc} isStreaming />);

    expect(container.querySelector('a')?.getAttribute('href')).toBe('https://example.com/doc');
  });

  it('parses a finished block once while the reply keeps growing', () => {
    const start = 'First paragraph, already complete.\n\nSecond';
    const { rerender } = render(<StreamingMarkdown content={start} isStreaming />);
    let content = start;
    for (const piece of [' paragraph.\n\nThird', ' paragraph goes on', '.\n\nFourth.']) {
      content += piece;
      rerender(<StreamingMarkdown content={content} isStreaming />);
      flushFrames(40);
    }

    const firstBlockParses = parsed.filter((input) => input.startsWith('First paragraph'));
    expect(firstBlockParses).toEqual(['First paragraph, already complete.\n\n']);
    expect(parsed.length).toBeGreaterThan(20);
  });

  it('keeps settling blocks after a tag shown as code', () => {
    const first = 'Shows `<details>` and `<!-- note -->`, where \\(x<y\\).\n\n';
    const { rerender } = render(<StreamingMarkdown content={`${first}Second`} isStreaming />);
    let content = `${first}Second`;
    for (const piece of [' paragraph.\n\nThird', ' paragraph goes on', '.\n\nFourth.']) {
      content += piece;
      rerender(<StreamingMarkdown content={content} isStreaming />);
      flushFrames(40);
    }

    // Each block goes to the parser with \( \) already turned into $ $.
    expect(parsed.filter((input) => input.startsWith('Shows'))).toEqual([first.replace('\\(x<y\\)', '$x<y$')]);
  });
});
