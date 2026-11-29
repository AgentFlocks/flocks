import { projectCalls, type CallRecord } from "./trajectoryCalls";
import {
  trajectorySegments,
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
  assistant: "bg-violet-500",
  "model-call": "bg-violet-500",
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
      <>
        <span>{tr("toolCall")}</span>
        <span aria-hidden="true"> · </span>
        <span>{record.title}</span>
      </>
    ) : (
      t(`trajectory.kinds.${record.title}`, { defaultValue: record.title })
    );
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

  const [collapsedCalls, setCollapsedCalls] = useState<Set<string>>(new Set());
  const records = useMemo(() => projectCalls(page?.records ?? []), [page]);
  const modelCalls = records.filter(
    (record) => record.kind === "model-call" && (record.childCount ?? 0) > 0,
  );
  const allCallsCollapsed =
    modelCalls.length > 0 &&
    modelCalls.every((record) => collapsedCalls.has(record.id));
  const selected = records.find((record) => record.id === selectedID);
  const filtered = useMemo(() => {
    const term = query.trim().toLocaleLowerCase();
    const matched = records.filter(
      (r) =>
        (kind === "all" || r.kind === kind) &&
        (!failedOnly || r.status === "error") &&
        (!term || json(r).toLocaleLowerCase().includes(term)),
    );
    const included = new Set(matched.map((r) => r.id));
    for (const r of matched) if (r.parentCallID) included.add(r.parentCallID);
    return records.filter((r) => included.has(r.id));
  }, [records, query, kind, failedOnly]);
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
      : items
          .filter(
            (record) =>
              query ||
              kind !== "all" ||
              failedOnly ||
              !record.parentCallID ||
              !collapsedCalls.has(record.parentCallID),
          )
          .map((record) => ({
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
  const segments = useMemo(() => {
    const included = new Set(filtered.map((r) => r.id));
    const timedMessages = new Set(
      (page?.records ?? [])
        .filter((r) => r.kind === "step-start")
        .map((r) => r.messageID),
    );
    const base = (page?.records ?? []).filter((r) =>
      r.kind === "step-start"
        ? included.has(r.messageID)
        : (r.kind !== "assistant" || !timedMessages.has(r.messageID)) &&
          r.kind !== "step-finish" &&
          included.has(r.id),
    );
    const replies = filtered
      .filter((r) => r.kind === "reply")
      .flatMap((r) =>
        (r.timingSpans ?? []).map((span) => ({
          ...r,
          start: span.start,
          end: span.end,
          durationMs: span.end == null ? null : span.end - span.start,
        })),
      );
    return trajectorySegments([...base, ...replies]);
  }, [page, filtered]);
  const omittedMs = segments.reduce(
    (sum, segment) => sum + segment.gapBeforeMs,
    0,
  );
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
    const target = r.kind === "step-start" ? r.messageID : r.id;
    setSelectedID(target);
    const selectedRecord = records.find((item) => item.id === target);
    const parent = selectedRecord?.kind === "model-call" ? selectedRecord.id : selectedRecord?.parentCallID;
    if (parent)
      setCollapsedCalls((old) => {
        const next = new Set(old);
        next.delete(parent);
        return next;
      });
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
  }, [selectedID, collapsed, collapsedCalls]);
  const navigate = (cursor?: string) => {
    setLoading(true);
    setPage(null);
    setSelectedID(undefined);
    setCollapsed(new Set());
    setCollapsedCalls(new Set());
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
            type="button"
            className={button}
            disabled={modelCalls.length === 0}
            onClick={() =>
              setCollapsedCalls(
                new Set(
                  allCallsCollapsed
                    ? []
                    : modelCalls.map((record) => record.id),
                ),
              )
            }
          >
            {tr(allCallsCollapsed ? "expandCalls" : "collapseCalls")}
          </button>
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
                {tr("modelLane")}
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
            <div
              className="flex overflow-x-auto pb-1"
              aria-label={tr("overview")}
            >
              {segments.map((segment, index) => {
                const span = Math.max(1, segment.end - segment.start);
                return (
                  <div
                    key={segment.start}
                    className="flex flex-1"
                    style={{ minWidth: segment.gapBeforeMs > 0 ? 380 : 280 }}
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
                    <div className="min-w-[280px] flex-1 px-1">
                      <div className="mb-2 flex justify-between text-[10px] text-zinc-500">
                        <span>
                          {tr("activitySegment")} {index + 1}
                        </span>
                        <span>{elapsedLabel(segment.end - segment.start)}</span>
                      </div>
                      <div className="flex gap-2">
                        <div className="flex w-10 shrink-0 flex-col gap-[5px] text-[10px] leading-[14px] text-zinc-500">
                          <span>{tr("kinds.user")}</span>
                          <span>{tr("modelLane")}</span>
                          <span>{tr("kinds.tool")}</span>
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="relative h-14">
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
                                  title={`${t(`trajectory.kinds.${r.title}`, { defaultValue: r.title })} · ${new Date(r.start!).toLocaleString()}${r.end != null ? ` → ${clockLabel(r.end)}` : ""} · ${duration(r.durationMs)}`}
                                  onClick={() => select(r)}
                                  className={`absolute h-3 min-w-1 rounded-sm ${r.status === "error" ? "bg-red-500" : (colors[r.kind] ?? "bg-zinc-400")} ${selectedID === (r.kind === "step-start" ? r.messageID : r.id) ? "ring-2 ring-zinc-900 dark:ring-white" : "opacity-75 hover:opacity-100"}`}
                                  style={{
                                    left: `${left}%`,
                                    width: `${Math.min(100 - left, Math.max(0.4, (length / span) * 100))}%`,
                                    top:
                                      r.kind === "tool"
                                        ? 38
                                        : r.kind === "user"
                                          ? 0
                                          : 19,
                                  }}
                                />
                              );
                            })}
                          </div>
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
                        <div
                          className={`relative flex items-stretch ${r.parentCallID ? "ml-12 bg-violet-50/30 pl-5 dark:bg-violet-950/10" : ""}`}
                        >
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
                              <span className="min-w-0 truncate text-xs text-zinc-500">
                                {r.kind === "model-call"
                                  ? `${r.model || tr("unknownModel")} · ${r.childCount} ${tr("records")}${r.tokens ? ` · ${r.tokens.input + r.tokens.output + r.tokens.reasoning} tokens` : ""}`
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
                          {r.kind === "model-call" && (
                            <button
                              type="button"
                              aria-label={tr("toggleCall")}
                              aria-expanded={!collapsedCalls.has(r.id)}
                              title={tr("toggleCall")}
                              className="shrink-0 border-b border-zinc-100 px-3 text-zinc-500 hover:bg-zinc-100 dark:border-zinc-800 dark:hover:bg-zinc-800"
                              onClick={() =>
                                setCollapsedCalls((old) => {
                                  const next = new Set(old);
                                  next.has(r.id)
                                    ? next.delete(r.id)
                                    : next.add(r.id);
                                  return next;
                                })
                              }
                            >
                              {collapsedCalls.has(r.id) ? (
                                <ChevronRight size={14} />
                              ) : (
                                <ChevronDown size={14} />
                              )}
                            </button>
                          )}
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
                    <dl className="mb-4 grid grid-cols-2 gap-2 text-xs">
                      <dt className="text-zinc-500">
                        {tr(
                          selected.kind === "model-call"
                            ? "modelDuration"
                            : "duration",
                        )}
                      </dt>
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
    </section>
  );
}
