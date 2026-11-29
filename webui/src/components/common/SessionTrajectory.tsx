import TrajectoryRequest from "./TrajectoryRequest";
import { requestSnapshot } from "./trajectoryInputs";
import TrajectoryRangeTrack, { type TimeRange } from "./TrajectoryRangeTrack";
import { totalInputTokens, projectCalls, type CallRecord } from "./trajectoryCalls";
import {
  trajectorySegments,
  overlapsRange,
  clockLabel,
  elapsedLabel,
} from "./trajectoryTimeline";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  Activity,
  ChevronDown,
  ChevronRight,
  Download,
  RefreshCw,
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
  "user-upload": "bg-blue-500",
  assistant: "bg-violet-500",
  preprocessing: "bg-zinc-400",
  reply: "bg-violet-500",
  reasoning: "bg-amber-500",
  tool: "bg-emerald-500",
};

export default function SessionTrajectory({
  sessionId,
}: {
  sessionId: string;
}) {
  const { t } = useTranslation("common");
  const tr = (key: string) => t(`trajectory.${key}`);
  const recordTitle = (record: TrajectoryRecord) =>
    record.kind === "tool" ? (
      <span>
        {tr("toolCall")}{" · "}<span>{record.title}</span>
      </span>
    ) : record.kind === "user-upload" ? (
      <span>{tr("kinds.user-upload")}{" · "}<span>{record.title}</span></span>
    ) : (
      t(`trajectory.kinds.${record.title}`, { defaultValue: record.title })
    );
  const usageLabel = (record: CallRecord) =>
    tr(
      record.kind === "reasoning"
        ? record.phaseUsage?.scope === "call"
          ? "callReasoningTokens"
          : "reasoningTokens"
        : record.phaseUsage?.scope === "call"
          ? "callOutputTokens"
          : "outputTokens",
    );
  const scroller = useRef<HTMLDivElement>(null);
  const overviewScroller = useRef<HTMLDivElement>(null);
  const pan = useRef<{ x: number; left: number } | null>(null);
  const panMoved = useRef(false);
  const [zoom, setZoom] = useState(1);
  const [overviewWidth, setOverviewWidth] = useState(0);
  const [range, setRange] = useState<TimeRange | null>(null);
  const chooseRange = (value: TimeRange | null) => { setRange(value); setLive(false); };
  useEffect(() => { setRange(null); setZoom(1); }, [sessionId]);
  useEffect(() => {
    const element = overviewScroller.current;
    if (!element) return;
    const resize = new ResizeObserver(() => setOverviewWidth(element.clientWidth));
    resize.observe(element);
    setOverviewWidth(element.clientWidth);
    const wheel = (e: WheelEvent) => {
      if (!e.altKey) return;
      e.preventDefault();
      setZoom(z => Math.max(0.5, Math.min(8, z * (e.deltaY < 0 ? 1.25 : 0.8))));
    };
    element.addEventListener("wheel", wheel, { passive: false });
    return () => { resize.disconnect(); element.removeEventListener("wheel", wheel); };
  });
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

  const records = useMemo(() => projectCalls(page?.records ?? []), [page]);
  const selected = records.find((record) => record.id === selectedID);
  const selectedIndex = records.findIndex(r => r.id === selectedID);
  const previousRequest = records.slice(0, Math.max(0, selectedIndex)).reverse().find(r => r.kind === "preprocessing");
  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase();
    const matched = records.filter(
      (r) =>
        (kind === "all" || r.kind === kind) &&
        (!range || overlapsRange(r, range)) &&
        (!failedOnly || r.status === "error") &&
        (!term || json(r).toLocaleLowerCase().includes(term)),
    );
    return matched;
  }, [records, query, kind, failedOnly, range]);
  const matchingIDs = useMemo(() => new Set(filtered.map((r) => r.id)), [filtered]);
  const groups = useMemo(() => {
    const grouped = new Map<string, CallRecord[]>();
    filtered.forEach((r) =>
      grouped.set(r.turnID, [...(grouped.get(r.turnID) ?? []), r]),
    );
    return Array.from(grouped.entries());
  }, [filtered]);
  const rows = groups.flatMap(([id, items]) => [
    {
      key: `turn:${id}`,
      turn: id,
      record: null as CallRecord | null,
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
    estimateSize: () => 40,
    overscan: 8,
    getItemKey: (index) => rows[index].key,
  });
  const segments = useMemo(
    () =>
      trajectorySegments(
        records.flatMap((r) =>
          r.kind === "reply"
            ? (r.timingSpans ?? []).map((span) => ({
                ...r,
                start: span.start,
                end: span.end,
                durationMs: span.end == null ? null : span.end - span.start,
              }))
            : [r],
        ),
      ),
    [records],
  );
  const omittedMs = segments.reduce(
    (sum, segment) => sum + segment.gapBeforeMs,
    0,
  );
  // Sum canonical model messages once, independent of visible phases and filters.
  const usage = (page?.records ?? []).filter((r) => r.kind === "assistant").reduce(
    (sum, r) => ({
      input: sum.input + totalInputTokens(r.tokens),
      output: sum.output + (r.tokens?.output ?? 0),
      reasoning: sum.reasoning + (r.tokens?.reasoning ?? 0),
      cacheRead: sum.cacheRead + (r.tokens?.cache?.read ?? 0),
      cacheWrite: sum.cacheWrite + (r.tokens?.cache?.write ?? 0),
    }),
    { input: 0, output: 0, reasoning: 0, cacheRead: 0, cacheWrite: 0 },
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
    setRange(null);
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
    <section
      aria-label={tr("title")}
      className="min-h-0 w-full flex-1 overflow-hidden bg-ui-canvas text-ui-text"
    >
      <div className="flex h-full min-h-0 flex-col">
        <header className="flex flex-wrap items-center gap-3 border-b border-zinc-200 px-5 py-4 dark:border-zinc-800">
          <Activity size={20} className="text-violet-500" />
          <h2 className="font-semibold">{tr("title")}</h2>
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-zinc-500" title={tr("usageSummaryHint")}>
            <span>{records.length} {tr("records")}</span>
            <span>{tr("inputTokens")} {usage.input.toLocaleString()}（{tr("cacheTokens")} {usage.cacheRead.toLocaleString()}）</span>
            <span>{tr("outputTokens")} { (usage.reasoning + usage.output).toLocaleString()}（{tr("summaryReasoning")} {usage.reasoning.toLocaleString()} · {tr("summaryReply")} {usage.output.toLocaleString()}）</span>
          </div>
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
            {["all", ...Array.from(new Set(records.map((r) => r.kind)))
              .filter((k) => k !== "file")
              .sort((a, b) => {
                const order = ["user", "preprocessing", "reasoning", "reply", "model-error", "tool", "user-upload"];
                const rank = (k: string) => order.indexOf(k) < 0 ? order.length : order.indexOf(k);
                return rank(a) - rank(b) || a.localeCompare(b);
              })].map((k) => (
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
        {segments.length > 0 && (
          <div className="mx-5 mb-3 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
              <span className="font-medium">
                {tr("overview")} ·{" "}
                {new Date(segments[0].start).toLocaleDateString()}
              </span>
              <span>
                {tr("segmentScale")}
                {omittedMs > 0 &&
                  ` · ${tr("omitted")} ${elapsedLabel(omittedMs)}`}
              </span>
            </div>
            <div className="mb-2 flex flex-wrap gap-3 text-[10px] text-zinc-500">
              <span className="flex items-center gap-1">
                <span className="h-2 w-2 rounded-sm bg-zinc-400" />
                {tr("kinds.preprocessing")}
              </span>
              <span className="flex items-center gap-1">
                <span className="h-2 w-2 rounded-sm bg-amber-500" />
                {tr("kinds.reasoning")}
              </span>
              <span className="flex items-center gap-1">
                <span className="h-2 w-2 rounded-sm bg-violet-500" />
                {tr("kinds.reply")}
              </span>
              <span className="flex items-center gap-1">
                <span className="h-2 w-2 rounded-sm bg-emerald-500" />
                {tr("kinds.tool")}
              </span>
            </div>
            <div className="mb-2 flex flex-wrap items-center gap-2 text-xs">
              <button className={button} aria-label={tr("zoomOut")} onClick={() => setZoom(z => Math.max(0.5, z / 1.5))}>−</button>
              <span>{Math.round(zoom * 100)}%</span>
              <button className={button} aria-label={tr("zoomIn")} onClick={() => setZoom(z => Math.min(8, z * 1.5))}>+</button>
              <button className={button} aria-label={tr("panLeft")} onClick={() => overviewScroller.current?.scrollBy({ left: -400, behavior: "smooth" })}>←</button>
              <button className={button} aria-label={tr("panRight")} onClick={() => overviewScroller.current?.scrollBy({ left: 400, behavior: "smooth" })}>→</button>
              <button className={button} onClick={() => { setZoom(1); chooseRange(null); overviewScroller.current?.scrollTo({ left: 0 }); }}>{tr("resetTimeline")}</button>
              <span className="text-zinc-500">{tr("timelineGestures")}</span>
              {range && <button className={button} onClick={() => chooseRange(null)}>{clockLabel(range.start)} → {clockLabel(range.end)} · {tr("clearRange")}</button>}
            </div>
            <div
              ref={overviewScroller}
              tabIndex={0}
              onKeyDown={e => { if (e.key === "Escape") chooseRange(null); }}
              onPointerDown={e => {
                if (e.button !== 2 && !e.shiftKey) return;
                panMoved.current = false;
                pan.current = { x: e.clientX, left: e.currentTarget.scrollLeft };
                e.currentTarget.setPointerCapture?.(e.pointerId);
                e.preventDefault();
              }}
              onPointerMove={e => {
                if (!pan.current) return;
                if (Math.abs(e.clientX - pan.current.x) > 3) panMoved.current = true;
                e.currentTarget.scrollLeft = pan.current.left - (e.clientX - pan.current.x);
              }}
              onPointerUp={() => { pan.current = null; }}
              onPointerCancel={() => { pan.current = null; }}
              onContextMenuCapture={e => { e.preventDefault(); if (panMoved.current) e.stopPropagation(); else chooseRange(null); panMoved.current = false; }}
              className="flex overflow-x-auto pb-1"
              aria-label={tr("overview")}
            >
              {segments.map((segment, index) => {
                const span = Math.max(1, segment.end - segment.start);
                return (
                  <div
                    key={segment.start}
                    className="flex shrink-0"
                    style={{ width: Math.max(segment.gapBeforeMs > 0 ? 380 : 280, overviewWidth / segments.length) * zoom }}
                  >
                    {segment.gapBeforeMs > 0 && (
                      <div
                        className="mx-2 flex w-20 shrink-0 flex-col items-center justify-center gap-1 border-x border-dashed border-zinc-300 px-1 text-center text-[10px] text-zinc-500 dark:border-zinc-700"
                        title={`${new Date(segments[index - 1].end).toLocaleString()} → ${new Date(segment.start).toLocaleString()}`}
                      >
                        <span className="text-base" aria-hidden="true">
                          //
                        </span>
                        <span>{tr("idleGap")}</span>
                        <span>{elapsedLabel(segment.gapBeforeMs)}</span>
                      </div>
                    )}
                    <div className="min-w-0 flex-1 px-1">
                      <div className="mb-2 flex justify-between text-[10px] text-zinc-500">
                        <button title={tr("selectSegment")} onClick={() => chooseRange({ start: segment.start, end: segment.end })}>
                          {tr("activitySegment")} {index + 1}
                        </button>
                        <span>{elapsedLabel(segment.end - segment.start)}</span>
                      </div>
                      <div className="flex gap-2">
                        <div className="flex w-10 shrink-0 flex-col gap-[5px] text-[10px] leading-[14px] text-zinc-500">
                          <span>{tr("kinds.user")}</span>
                          <span>{tr("modelLane")}</span>
                          <span>{tr("kinds.tool")}</span>
                        </div>
                        <div className="min-w-0 flex-1">
                          <TrajectoryRangeTrack start={segment.start} end={segment.end} range={range} onRange={chooseRange} label={`${tr("selectRange")} ${index + 1}`}>
                            {[0, 0.5, 1].map((fraction) => (
                              <div
                                key={fraction}
                                className="pointer-events-none absolute inset-y-0 border-l border-dashed border-zinc-200 dark:border-zinc-800"
                                style={{ left: `${fraction * 100}%` }}
                              />
                            ))}
                            {segment.records.map((r) => {
                              const left = Math.max(
                                0,
                                Math.min(
                                  99.5,
                                  ((r.start! - segment.start) / span) * 100,
                                ),
                              );
                              const length =
                                r.end == null
                                  ? 0
                                  : Math.max(0, r.end - r.start!);
                              return (
                                <button
                                  key={`${r.id}:${r.start}`}
                                  aria-label={`${t(`trajectory.kinds.${r.title}`, { defaultValue: r.title })} ${duration(r.durationMs)}`}
                                  title={`${t(`trajectory.kinds.${r.title}`, { defaultValue: r.title })} · ${new Date(r.start!).toLocaleString()}${r.end != null ? ` → ${clockLabel(r.end)}` : ""} · ${duration(r.durationMs)}${r.kind === "preprocessing" ? ` · ${tr("ttft")}: ${duration((r as CallRecord).ttftMs ?? null)} · ${tr("generationTime")}: ${duration((r as CallRecord).generationMs ?? null)}` : ""}`}
                                  onClick={() => select(r)}
                                  className={`absolute h-3 min-w-1 rounded-sm ${!matchingIDs.has(r.id) ? "bg-zinc-300 dark:bg-zinc-700 opacity-40 hover:opacity-70" : r.status === "error" ? "bg-red-500" : (colors[r.kind] ?? "bg-zinc-400")} ${selectedID === r.id ? "ring-2 ring-zinc-900 dark:ring-white" : matchingIDs.has(r.id) ? "opacity-75 hover:opacity-100" : ""}`}
                                  style={{
                                    left: `${left}%`,
                                    width: `${Math.min(100 - left, Math.max(0.4, (length / span) * 100))}%`,
                                    top:
                                      r.kind === "tool"
                                        ? 38
                                        : (r.kind === "user" || r.kind === "user-upload")
                                          ? 0
                                          : 19,
                                  }}
                                />
                              );
                            })}
                          </TrajectoryRangeTrack>
                          <div className="mt-1 flex justify-between gap-2 text-[10px] tabular-nums text-zinc-500">
                            <span
                              title={new Date(segment.start).toLocaleString()}
                            >
                              {clockLabel(segment.start)}
                            </span>
                            {segment.end - segment.start >= 2000 && (
                              <span>
                                {clockLabel(segment.start + span / 2)}
                              </span>
                            )}
                            {segment.end > segment.start && (
                              <span
                                title={new Date(segment.end).toLocaleString()}
                              >
                                {clockLabel(segment.end)}
                              </span>
                            )}
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                );
              })}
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
                          {tr("turn")}{" "}
                          {records.find((record) => record.turnID === row.turn)
                            ?.turnNumber ?? "—"}{" "}
                          · {row.turn.slice(-8)}{" "}
                          <span className="text-zinc-500">
                            ({row.count} {tr("records")})
                          </span>
                        </button>
                      ) : (
                        <div className="relative flex items-stretch">
                          <button
                            onClick={() => select(r)}
                            aria-pressed={selectedID === r.id}
                            className={`flex h-10 min-w-0 w-full items-center gap-3 border-b border-zinc-100 px-4 py-2 text-left hover:bg-violet-50 dark:border-zinc-800 dark:hover:bg-zinc-900 ${selectedID === r.id ? "bg-violet-50 dark:bg-zinc-900" : ""}`}
                          >
                            <span
                              className={`h-2 w-2 shrink-0 rounded-full ${r.status === "error" ? "bg-red-500" : (colors[r.kind] ?? "bg-zinc-400")}`}
                            />
                            <span className="flex min-w-0 flex-1 items-center gap-2 overflow-hidden whitespace-nowrap">
                              <span className="flex shrink-0 items-center gap-2 text-xs font-semibold">
                                {recordTitle(r)}
                                <span className="font-normal text-zinc-500">
                                  {t(`trajectory.status.${r.status}`, {
                                    defaultValue: r.status,
                                  })}
                                  {r.archived ? ` · ${tr("archived")}` : ""}
                                </span>
                              </span>
                              {r.attachments?.map((file) => (
                                <span key={file.id} title={file.title} className="max-w-40 shrink-0 truncate rounded bg-blue-50 px-1.5 text-xs text-blue-700 dark:bg-blue-950 dark:text-blue-300">
                                  {file.title}
                                </span>
                              ))}
                              {r.phaseUsage && (
                                <span
                                  className="shrink-0 text-[11px] font-normal text-zinc-500"
                                  title={
                                    r.phaseUsage.scope === "call"
                                      ? tr(
                                          r.kind === "reasoning"
                                            ? "reasoningUsageHint"
                                            : "outputUsageHint",
                                        )
                                      : undefined
                                  }
                                >
                                  {usageLabel(r)}{" "}
                                  {r.phaseUsage.value == null
                                    ? tr("tokensUnknown")
                                    : r.phaseUsage.value.toLocaleString()}
                                </span>
                              )}
                              <span className="min-w-0 truncate text-xs text-zinc-500">
                                {r.kind === "preprocessing"
                                  ? `${r.model || tr("unknownModel")}${r.tokens ? ` · ${tr("inputTokens")} ${totalInputTokens(r.tokens).toLocaleString()} tokens` : ""}`
                                  : r.text ||
                                    json(
                                      r.error ??
                                        r.output ??
                                        r.input ??
                                        undefined,
                                    )}
                              </span>
                            </span>
                            <span className="flex shrink-0 items-center gap-2 whitespace-nowrap text-right text-[11px] tabular-nums text-zinc-500">
                              <span>{duration(r.durationMs)}</span>
                              <span aria-hidden="true">·</span>
                              <span>
                                {r.start == null
                                  ? tr("timeUnknown")
                                  : new Date(r.start).toLocaleTimeString()}
                              </span>
                            </span>
                          </button>
                        </div>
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
                    {recordTitle(selected)}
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
                    {selected.kind === "preprocessing" && (
                      <p className="mb-3 text-xs text-zinc-500">
                        {tr("preprocessingHint")}
                      </p>
                    )}
                    {selected.kind === "preprocessing" && (
                      <p className="mb-3 text-xs text-zinc-500">
                        {tr(selected.input == null ? "requestInputMissing" : "requestInputHint")}
                      </p>
                    )}
                    {selected.kind === "preprocessing" && selected.input != null && <TrajectoryRequest key={selected.id} input={selected.input} previous={previousRequest?.input} />}
                    <dl className="mb-4 grid grid-cols-2 gap-2 text-xs">
                      <dt className="text-zinc-500">{tr("duration")}</dt>
                      <dd>{duration(selected.durationMs)}</dd>
                      {selected.model && (
                        <>
                          <dt>{tr("modelLane")}</dt>
                          <dd>{selected.model}</dd>
                        </>
                      )}
                      <dt className="text-zinc-500">{tr("start")}</dt>
                      <dd>
                        {selected.start == null
                          ? tr("timeUnknown")
                          : new Date(selected.start).toLocaleString()}
                      </dd>
                      {selected.kind === "preprocessing" && <>
                        <dt>{tr("ttft")}</dt><dd>{duration(selected.ttftMs ?? null)}</dd>
                        <dt>{tr("generationTime")}</dt><dd>{duration(selected.generationMs ?? null)}</dd>
                      </>}
                      {selected.phaseUsage && (
                        <>
                          <dt>{usageLabel(selected)}</dt>
                          <dd>
                            {selected.phaseUsage.value == null
                              ? tr("tokensUnknown")
                              : selected.phaseUsage.value.toLocaleString()}
                          </dd>
                        </>
                      )}
                      {selected.tokens && (
                        <>
                          {selected.kind === "preprocessing" ? (
                            <>
                              <dt>{tr("inputTokens")}</dt>
                              <dd>{totalInputTokens(selected.tokens).toLocaleString()}</dd>
                            </>
                          ) : (
                            <>
                              <dt>Tokens (in / out / reasoning)</dt>
                              <dd>
                                {totalInputTokens(selected.tokens).toLocaleString()} /{" "}
                                {selected.tokens.output} /{" "}
                                {selected.tokens.reasoning}
                              </dd>
                            </>
                          )}
                          <dt>Cache (read / write)</dt>
                          <dd>
                            {selected.tokens.cache?.read ?? "—"} /{" "}
                            {selected.tokens.cache?.write ?? "—"}
                          </dd>
                        </>
                      )}
                    </dl>
                    {selected.kind === "preprocessing" && <p className="mb-3 text-xs text-zinc-500">{tr("timingHint")}</p>}
                    {!!selected.attachments?.length && (
                      <section className="mb-4">
                        <h4 className="mb-2 text-xs font-semibold text-zinc-500">{tr("kinds.file")}</h4>
                        <ul className="space-y-2 text-xs">
                          {selected.attachments.map((file) => (
                            <li key={file.id} className="break-all rounded-lg bg-zinc-50 p-3 dark:bg-zinc-900">
                              {file.title}
                              <span className="ml-2 text-zinc-500">{(file.raw as { mime?: string } | null)?.mime}</span>
                            </li>
                          ))}
                        </ul>
                      </section>
                    )}
                    {selected.phaseUsage?.scope === "call" && (
                      <p className="mb-3 text-xs text-zinc-500">
                        {tr(
                          selected.kind === "reasoning"
                            ? "reasoningUsageHint"
                            : "outputUsageHint",
                        )}
                      </p>
                    )}
                    {(
                      [
                        ["text", selected.text || undefined],
                        ["input", selected.kind === "preprocessing" && requestSnapshot(selected.input) ? undefined : selected.input],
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
    </section>
  );
}
