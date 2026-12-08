import { lazy, Suspense, type ReactNode } from 'react';
import remarkGfm from 'remark-gfm';

const ReactMarkdown = lazy(() => import('react-markdown'));

/**
 * A scene's README as Markdown. Only what the package itself carries is shown:
 * raw HTML stays text, scripts never run, and an image is not fetched (an
 * external one is named unavailable, a package one by its alt text).
 */
export default function SceneMarkdown({ content }: { content: string }) {
  return (
    <Suspense fallback={<pre className="whitespace-pre-wrap text-sm text-gray-700">{content}</pre>}>
      <div className="prose prose-sm max-w-none text-gray-800 prose-headings:text-gray-900 prose-code:before:content-none prose-code:after:content-none">
        <ReactMarkdown
          remarkPlugins={[remarkGfm]}
          skipHtml
          components={{
            img: ({ alt, src }) => (
              <span className="inline-block rounded border border-dashed border-gray-300 px-2 py-0.5 text-xs text-gray-500">
                {/^https?:\/\//i.test(String(src ?? '')) ? `外部资源不可用：${alt || src}` : `图片：${alt || src}`}
              </span>
            ),
            a: ({ href, children }) => {
              const url = String(href ?? '');
              if (!/^https?:\/\//i.test(url)) return <span>{children as ReactNode}</span>;
              return <a href={url} target="_blank" rel="noopener noreferrer">{children as ReactNode}</a>;
            },
          }}
        >
          {content}
        </ReactMarkdown>
      </div>
    </Suspense>
  );
}
