import { useState } from "react";
import { useTranslation } from "react-i18next";
import { requestSnapshot, requestSections, sequenceChange } from "./trajectoryInputs";

export default function TrajectoryRequest({ input, previous, onCompare }: { input: unknown; previous?: unknown; onCompare?: () => void }) {
  const { t } = useTranslation("common");
  const tr = (k: string) => t(`trajectory.${k}`);
  const [tab, setTab] = useState("prompts");
  const current = requestSnapshot(input), prior = requestSnapshot(previous);
  if (!current) return null;
  const sections = requestSections(current), old = prior ? requestSections(prior) : null;
  const valid = old && !current.truncated && !prior?.truncated;
  return <section className="mb-4" aria-label={tr("requestInspector")}>
    <h4 className="mb-2 text-xs font-semibold">{tr("requestInspector")}</h4>
    {(current.truncated || current.redacted) && <p className="mb-2 text-xs text-amber-700">{current.truncated ? tr("snapshotTruncated") : ""} {current.redacted ? tr("snapshotRedacted") : ""}</p>}
    <div className="mb-3 flex flex-wrap gap-1" role="group" aria-label={tr("requestInspector")}>
      {["prompts", "context", "tools", "options", "changes"].map(k => <button key={k} aria-pressed={tab === k} onClick={() => { setTab(k); if (k === "changes") onCompare?.(); }} className={`rounded border px-2 py-1 text-xs ${tab === k ? "bg-violet-100 dark:bg-violet-950" : ""}`}>{tr(`request_${k}`)}</button>)}
    </div>
    {tab === "changes" ? <>
      <p className="mb-2 text-xs text-zinc-500">{tr(valid ? "comparisonScope" : "comparisonMissing")}</p>
      {valid && (["prompts", "context", "tools"] as const).map(k => {
        const diff = sequenceChange(old[k], sections[k]);
        return <details key={k} className="mb-2" open={diff.before.length > 0 || diff.after.length > 0}>
          <summary className="text-xs">{tr(`request_${k}`)} · {tr("unchanged")} {diff.unchanged} · −{diff.before.length} / +{diff.after.length}</summary>
          <p className="mt-2 text-xs">{tr("beforeChange")}</p><pre className="whitespace-pre-wrap break-words text-xs">{JSON.stringify(diff.before, null, 2)}</pre>
          <p className="mt-2 text-xs">{tr("afterChange")}</p><pre className="whitespace-pre-wrap break-words text-xs">{JSON.stringify(diff.after, null, 2)}</pre>
        </details>;
      })}
      {valid && <details><summary className="text-xs">{tr("request_options")} · {tr(JSON.stringify(old.options) === JSON.stringify(sections.options) ? "unchanged" : "changed")}</summary><pre className="whitespace-pre-wrap break-words text-xs">{JSON.stringify({ before: old.options, after: sections.options }, null, 2)}</pre></details>}
    </> : <pre className="max-h-[60vh] overflow-auto whitespace-pre-wrap break-words rounded bg-zinc-50 p-3 text-xs leading-5 dark:bg-zinc-900">{JSON.stringify(sections[tab as keyof typeof sections], null, 2)}</pre>}
  </section>;
}
