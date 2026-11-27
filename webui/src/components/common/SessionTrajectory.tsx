import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import {
  Activity,
  ChevronDown,
  ChevronRight,
  Download,
  RefreshCw,
  X,
} from "lucide-react";
import { useTranslation } from "react-i18next";
import { useVirtualizer } from "@tanstack/react-virtual";
import {
  getTrajectory,
  type TrajectoryPage,
  type TrajectoryRecord,
} from "@/api/trajectory";
import { extractErrorMessage } from "@/utils/error";

const json = (value: unknown) =>
  typeof value === "string" ? value : (JSON.stringify(value, null, 2) ?? "");
const duration = (value: number | null) =>
  value == null
    ? "—"
    : value < 1000
      ? `${value} ms`
      : `${(value / 1000).toFixed(2)} s`;
const colors: Record<string, string> = {
  user: "bg-blue-500",
  assistant: "bg-violet-500",
  reasoning: "bg-amber-500",
  tool: "bg-emerald-500",
};

export default function SessionTrajectory({
  sessionId,
}: {
  sessionId: string;
}) {
  const { t } = useTranslation("common");
  const [open, setOpen] = useState(false);
  return (
    <>
      <button
        type="button"
        title={t("trajectory.title")}
        aria-label={t("trajectory.title")}
        onClick={() => setOpen(true)}
        className="flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-lg px-2.5 text-xs font-medium text-ui-secondary transition-colors hover:bg-ui-hover hover:text-ui-text"
      >
        <Activity className="h-3.5 w-3.5" />
        <span>{t("trajectory.title")}</span>
      </button>
      {open &&
        createPortal(
          <TrajectoryDialog
            key={sessionId}
            sessionId={sessionId}
            onClose={() => setOpen(false)}
          />,
          document.body,
        )}
    </>
  );
}

export function TrajectoryDialog({
  sessionId,
  onClose,
}: {
  sessionId: string;
  onClose: () => void;
}) {
  const { t } = useTranslation("common");
  const tr = (key: string) => t(`trajectory.${key}`);
  const dialog = useRef<HTMLDialogElement>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const [page, setPage] = useState<TrajectoryPage | null>(null);
  const [before, setBefore] = useState<string>();
  const [refresh, setRefresh] = useState(0);
  const [live, setLive] = useState(true);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("all");
  const [failedOnly, setFailedOnly] = useState(false);
  const [selectedID, setSelectedID] = useState<string>();
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [tab, setTab] = useState<"summary" | "raw">("summary");

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    dialog.current?.showModal();
    return () => {
      previous?.focus();
    };
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async () => {
      try {
        const result = await getTrajectory(
          sessionId,
          before,
          controller.signal,
        );
        if (controller.signal.aborted) return;
        setPage(result);
        setError("");
      } catch (err) {
        if (!controller.signal.aborted) setError(extractErrorMessage(err));
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (live && !before) timer = setTimeout(load, 3000);
        }
      }
    };
    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [sessionId, before, refresh, live]);

  const records = page?.records ?? [];
  const selected = records.find((record) => record.id === selectedID);
  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase();
    return (page?.records ?? []).filter(
      (r) =>
        (kind === "all" || r.kind === kind) &&
        (!failedOnly || r.status === "error") &&
        (!term || json(r).toLocaleLowerCase().includes(term)),
    );
  }, [page, query, kind, failedOnly]);
  const groups = useMemo(() => {
    const grouped = new Map<string, TrajectoryRecord[]>();
    filtered.forEach((r) =>
      grouped.set(r.turnID, [...(grouped.get(r.turnID) ?? []), r]),
    );
    return Array.from(grouped.entries());
  }, [filtered]);
  const rows = groups.flatMap(([id, items]) => [
    {
      key: `turn:${id}`,
      turn: id,
      record: null as TrajectoryRecord | null,
      count: items.length,
    },
    ...(!query && collapsed.has(id)
      ? []
      : items.map((record) => ({
          key: record.id,
          turn: id,
          record,
          count: 0,
        }))),
  ]);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scroller.current,
    estimateSize: () => 68,
    overscan: 8,
    getItemKey: (index) => rows[index].key,
  });
  const timed = filtered.filter((r) => r.start != null);
  const start = Math.min(...timed.map((r) => r.start!));
  const end = Math.max(...timed.map((r) => r.end ?? r.start!));
  const span = Math.max(1, end - start);
  const tokens = records.reduce(
    (sum, r) =>
      sum +
      (r.tokens?.input ?? 0) +
      (r.tokens?.output ?? 0) +
      (r.tokens?.reasoning ?? 0),
    0,
  );
  const select = (r: TrajectoryRecord) => {
    setLive(false);
    setSelectedID(r.id);
    setCollapsed((old) => {
      const next = new Set(old);
      next.delete(r.turnID);
      return next;
    });
  };
  useEffect(() => {
    if (live && !before && !query && !selectedID && rows.length) {
      virtualizer.scrollToIndex(rows.length - 1, { align: "end" });
    }
  }, [page, live, before, query, selectedID]);
  useEffect(() => {
    if (!selectedID) return;
    const index = rows.findIndex((row) => row.record?.id === selectedID);
    if (index >= 0) virtualizer.scrollToIndex(index, { align: "auto" });
  }, [selectedID, collapsed]);
  const navigate = (cursor?: string) => {
    setLoading(true);
    setPage(null);
    setSelectedID(undefined);
    setCollapsed(new Set());
    setBefore(cursor);
    setRefresh((n) => n + 1);
    scroller.current?.scrollTo({ top: 0 });
  };
  const exportPage = () => {
    const url = URL.createObjectURL(
      new Blob([JSON.stringify(page, null, 2)], { type: "application/json" }),
    );
    const link = document.createElement("a");
    link.href = url;
    link.download = `trajectory-${sessionId}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  const button =
    "rounded-lg border border-zinc-200 px-3 py-1.5 text-xs hover:bg-zinc-100 disabled:opacity-40 dark:border-zinc-700 dark:hover:bg-zinc-800";
  return (
    <dialog
      ref={dialog}
      onCancel={(e) => {
        e.preventDefault();
        onClose();
      }}
      aria-label={tr("title")}
      className="fixed inset-0 m-auto h-[90dvh] w-[96vw] max-w-[1440px] max-h-none rounded-2xl border border-zinc-200 bg-white p-0 text-zinc-900 shadow-2xl backdrop:bg-black/50 dark:border-zinc-700 dark:bg-zinc-950 dark:text-zinc-100"
    >
      <div className="flex h-full min-h-0 flex-col">
        <header className="flex flex-wrap items-center gap-3 border-b border-zinc-200 px-5 py-4 dark:border-zinc-800">
          <Activity size={20} className="text-violet-500" />
          <h2 className="font-semibold">{tr("title")}</h2>
          <span className="text-xs text-zinc-500">
            {records.length} {tr("records")} · {tokens.toLocaleString()} tokens
          </span>
          <div className="ml-auto flex items-center gap-2">
            <button
              className={button}
              disabled={!page}
              onClick={exportPage}
              title={tr("export")}
              aria-label={tr("export")}
            >
              <Download size={15} />
            </button>
            <button
              className={button}
              onClick={() => setRefresh((n) => n + 1)}
              title={tr("refresh")}
              aria-label={tr("refresh")}
            >
              <RefreshCw size={15} />
            </button>
            <button
              className={button}
              onClick={onClose}
              aria-label={tr("close")}
            >
              <X size={16} />
            </button>
          </div>
        </header>
        <div className="flex flex-wrap items-center gap-2 px-5 py-3">
          <input
            autoFocus
            type="search"
            aria-label={tr("search")}
            placeholder={tr("search")}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            className="min-w-40 flex-1 rounded-lg border border-zinc-200 bg-transparent px-3 py-2 text-sm dark:border-zinc-700"
          />
          <select
            aria-label={tr("filter")}
            value={kind}
            onChange={(e) => setKind(e.target.value)}
            className={`${button} bg-white dark:bg-zinc-900`}
          >
            {["all", ...new Set(records.map((r) => r.kind))].map((k) => (
              <option key={k} value={k}>
                {k === "all"
                  ? tr("all")
                  : t(`trajectory.kinds.${k}`, { defaultValue: k })}
              </option>
            ))}
          </select>
          <label className="flex items-center gap-1 text-xs">
            <input
              type="checkbox"
              checked={failedOnly}
              onChange={(e) => setFailedOnly(e.target.checked)}
            />
            {tr("errors")}
          </label>
          <label className="flex items-center gap-1 text-xs">
            <input
              type="checkbox"
              checked={live && !before}
              disabled={!!before}
              onChange={(e) => {
                setLive(e.target.checked);
                if (e.target.checked) setSelectedID(undefined);
              }}
            />
            {tr("live")}
          </label>
          <button
            className={button}
            onClick={() =>
              setCollapsed(
                new Set(collapsed.size ? [] : groups.map(([id]) => id)),
              )
            }
          >
            {collapsed.size ? tr("expand") : tr("collapse")}
          </button>
        </div>
        {error && (
          <div
            role="alert"
            className="mx-5 mb-2 rounded bg-red-50 p-2 text-sm text-red-700"
          >
            {error}
          </div>
        )}
        {timed.length > 0 && (
          <div className="mx-5 mb-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
            <div className="mb-2 flex justify-between text-[11px] text-zinc-500">
              <span>
                {tr("overview")} · {new Date(start).toLocaleTimeString()}
              </span>
              <span>{duration(end - start)}</span>
            </div>
            <div className="relative h-14" aria-label={tr("overview")}>
              {timed.map((r) => (
                <button
                  key={r.id}
                  aria-label={`${r.title} ${duration(r.durationMs)}`}
                  title={`${r.title} · ${new Date(r.start!).toLocaleTimeString()} · ${duration(r.durationMs)}`}
                  onClick={() => select(r)}
                  className={`absolute h-3 min-w-1 rounded-sm ${r.status === "error" ? "bg-red-500" : (colors[r.kind] ?? "bg-zinc-400")} ${selectedID === r.id ? "ring-2 ring-zinc-900 dark:ring-white" : "opacity-75 hover:opacity-100"}`}
                  style={{
                    left: `${Math.min(99.5, ((r.start! - start) / span) * 100)}%`,
                    width: `${Math.min(100 - ((r.start! - start) / span) * 100, Math.max(0.4, ((r.durationMs ?? 0) / span) * 100))}%`,
                    top: r.kind === "tool" ? 38 : r.kind === "user" ? 0 : 19,
                  }}
                />
              ))}
            </div>
          </div>
        )}
        <div className="flex min-h-0 flex-1 flex-col border-t border-zinc-200 md:flex-row dark:border-zinc-800">
          <section className="flex min-h-0 min-w-0 flex-1 flex-col">
            <div className="flex flex-wrap items-center gap-2 border-b border-zinc-100 px-4 py-2 text-xs text-zinc-500 dark:border-zinc-800">
              <button
                className={button}
                disabled={loading || !page?.hasOlder}
                onClick={() => navigate(page?.before ?? undefined)}
              >
                {tr("older")}
              </button>
              <button
                className={button}
                disabled={loading || !before}
                onClick={() => navigate()}
              >
                {tr("latest")}
              </button>
              <span>{tr("pageHint")}</span>
            </div>
            <div
              ref={scroller}
              className="min-h-32 flex-1 overflow-auto"
              onWheel={(e) => {
                if (e.deltaY < 0) setLive(false);
              }}
              onTouchMove={() => setLive(false)}
              onPointerDown={() => setLive(false)}
            >
              {loading && (
                <p role="status" className="p-6 text-sm text-zinc-500">
                  {tr("loading")}
                </p>
              )}
              {!loading && !filtered.length && (
                <p className="p-6 text-sm text-zinc-500">
                  {tr(records.length ? "noMatches" : "empty")}
                </p>
              )}
              <div
                style={{
                  height: virtualizer.getTotalSize(),
                  position: "relative",
                  width: "100%",
                }}
              >
                {virtualizer.getVirtualItems().map((item) => {
                  const row = rows[item.index],
                    r = row.record;
                  return (
                    <div
                      key={row.key}
                      ref={virtualizer.measureElement}
                      data-index={item.index}
                      style={{
                        position: "absolute",
                        top: 0,
                        left: 0,
                        width: "100%",
                        transform: `translateY(${item.start}px)`,
                      }}
                    >
                      {!r ? (
                        <button
                          className="flex w-full items-center gap-2 bg-zinc-50 px-4 py-3 text-left text-xs font-medium dark:bg-zinc-900"
                          aria-expanded={!collapsed.has(row.turn)}
                          onClick={() =>
                            setCollapsed((old) => {
                              const next = new Set(old);
                              next.has(row.turn)
                                ? next.delete(row.turn)
                                : next.add(row.turn);
                              return next;
                            })
                          }
                        >
                          {collapsed.has(row.turn) ? (
                            <ChevronRight size={14} />
                          ) : (
                            <ChevronDown size={14} />
                          )}
                          {tr("turn")} · {row.turn.slice(-8)}{" "}
                          <span className="text-zinc-500">({row.count})</span>
                        </button>
                      ) : (
                        <button
                          onClick={() => select(r)}
                          aria-pressed={selectedID === r.id}
                          className={`flex w-full items-start gap-3 border-b border-zinc-100 px-4 py-3 text-left hover:bg-violet-50 dark:border-zinc-800 dark:hover:bg-zinc-900 ${selectedID === r.id ? "bg-violet-50 dark:bg-zinc-900" : ""}`}
                        >
                          <span
                            className={`mt-1.5 h-2 w-2 shrink-0 rounded-full ${r.status === "error" ? "bg-red-500" : (colors[r.kind] ?? "bg-zinc-400")}`}
                          />
                          <span className="min-w-0 flex-1">
                            <span className="flex flex-wrap gap-2 text-xs font-semibold">
                              {t(`trajectory.kinds.${r.title}`, {
                                defaultValue: r.title,
                              })}
                              <span className="font-normal text-zinc-500">
                                {t(`trajectory.status.${r.status}`, {
                                  defaultValue: r.status,
                                })}
                                {r.archived ? ` · ${tr("archived")}` : ""}
                              </span>
                            </span>
                            <span className="mt-1 block truncate text-xs text-zinc-500">
                              {r.text || json(r.error ?? r.output ?? r.input)}
                            </span>
                          </span>
                          <span className="shrink-0 text-right text-[11px] text-zinc-500">
                            {duration(r.durationMs)}
                            <br />
                            {r.start == null
                              ? "—"
                              : new Date(r.start).toLocaleTimeString()}
                          </span>
                        </button>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          </section>
          <aside className="max-h-[45%] min-h-28 overflow-auto border-t border-zinc-200 p-4 md:max-h-none md:w-[42%] md:border-l md:border-t-0 dark:border-zinc-800">
            {!selected ? (
              <p className="py-8 text-center text-sm text-zinc-500">
                {tr("select")}
              </p>
            ) : (
              <>
                <div className="mb-3 flex items-center gap-2">
                  <h3 className="min-w-0 flex-1 truncate text-sm font-semibold">
                    {selected.title}
                  </h3>
                  {(["summary", "raw"] as const).map((value) => (
                    <button
                      key={value}
                      className={`${button} ${tab === value ? "bg-violet-100 dark:bg-violet-950" : ""}`}
                      onClick={() => setTab(value)}
                    >
                      {tr(value)}
                    </button>
                  ))}
                </div>
                {tab === "raw" ? (
                  <pre className="whitespace-pre-wrap break-words text-xs leading-5">
                    {json(selected.raw)}
                  </pre>
                ) : (
                  <>
                    <dl className="mb-4 grid grid-cols-2 gap-2 text-xs">
                      <dt className="text-zinc-500">{tr("duration")}</dt>
                      <dd>{duration(selected.durationMs)}</dd>
                      <dt className="text-zinc-500">{tr("start")}</dt>
                      <dd>
                        {selected.start == null
                          ? "—"
                          : new Date(selected.start).toLocaleString()}
                      </dd>
                      {selected.tokens && (
                        <>
                          <dt>Tokens (in / out / reasoning)</dt>
                          <dd>
                            {selected.tokens.input} / {selected.tokens.output} /{" "}
                            {selected.tokens.reasoning}
                          </dd>
                          <dt>Cache (read / write)</dt>
                          <dd>
                            {selected.tokens.cache?.read ?? "—"} /{" "}
                            {selected.tokens.cache?.write ?? "—"}
                          </dd>
                        </>
                      )}
                    </dl>
                    {(
                      [
                        ["text", selected.text || undefined],
                        ["input", selected.input],
                        ["output", selected.output],
                        ["error", selected.error],
                      ] as const
                    )
                      .filter(
                        ([, value]) => value !== undefined && value !== null,
                      )
                      .map(([label, value]) => (
                        <section key={label} className="mb-4">
                          <h4 className="mb-2 text-xs font-semibold text-zinc-500">
                            {tr(label)}
                          </h4>
                          <pre className="whitespace-pre-wrap break-words rounded-lg bg-zinc-50 p-3 text-xs leading-5 dark:bg-zinc-900">
                            {json(value)}
                          </pre>
                        </section>
                      ))}
                  </>
                )}
              </>
            )}
          </aside>
        </div>
      </div>
    </dialog>
  );
}
