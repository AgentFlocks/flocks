import type { TrajectoryRecord } from "@/api/trajectory";

export interface CallRecord extends TrajectoryRecord {
  parentCallID?: string;
  model?: string;
  childCount?: number;
  timingSpans?: Array<{ start: number; end: number | null }>;
}

/** Display hierarchy only: canonical records and timing markers remain unchanged. */
export function projectCalls(source: TrajectoryRecord[]): CallRecord[] {
  const calls = new Set(
    source.filter((r) => r.kind === "assistant").map((r) => r.messageID),
  );
  const result: CallRecord[] = [];
  for (const record of source) {
    if (record.kind === "step-start" || record.kind === "step-finish") continue;
    if (record.kind !== "assistant") {
      if (record.kind !== "reasoning" || !calls.has(record.messageID))
        result.push({ ...record });
      continue;
    }
    const related = source.filter(
      (r) => r.messageID === record.messageID && r.id !== record.id,
    );
    const activity = related.filter((r) => r.kind === "step-start");
    const info = (
      record.raw as {
        info?: { modelID?: string; providerID?: string; finish?: string };
      } | null
    )?.info;
    // Use recorded intervals only, never count tool execution pauses as model activity.
    const intervals = activity
      .filter((r) => r.start != null && r.end != null)
      .map((r) => [r.start!, Math.max(r.start!, r.end!)])
      .sort((a, b) => a[0] - b[0]);
    let total = 0,
      lastEnd = -Infinity;
    for (const [start, end] of intervals) {
      total += Math.max(0, end - Math.max(start, lastEnd));
      lastEnd = Math.max(lastEnd, end);
    }
    const completedActivity =
      activity.length > 0 &&
      activity.every((r) => r.start != null && r.end != null);
    result.push({
      ...record,
      kind: "model-call",
      title: "model-call",
      text: "",
      model: [info?.providerID, info?.modelID].filter(Boolean).join(" / "),
      status:
        record.status === "pending" && info?.finish
          ? "completed"
          : record.status === "pending" && completedActivity
            ? "recorded"
            : record.status,
      durationMs: activity.length
        ? completedActivity
          ? total
          : null
        : record.durationMs,
      childCount:
        related.filter((r) => r.kind === "reasoning").length +
        (record.text ? 1 : 0),
      raw: {
        message: record.raw,
        activity: related
          .filter((r) => ["step-start", "step-finish"].includes(r.kind))
          .map((r) => r.raw),
      },
    });
    result.push(
      ...related
        .filter((r) => r.kind === "reasoning")
        .map((r) => ({ ...r, parentCallID: record.id })),
    );
    if (record.text) {
      const parts = (
        record.raw as {
          parts?: Array<{
            type?: string;
            text?: string;
            time?: { start?: number; end?: number };
          }>;
        } | null
      )?.parts;
      const textParts = (parts ?? []).filter(
        (part) => part.type === "text" && part.text,
      );
      const timingSpans = textParts.flatMap((part) => {
        const start = part.time?.start;
        if (typeof start !== "number" || !Number.isFinite(start)) return [];
        const end = part.time?.end;
        return [
          {
            start,
            end:
              typeof end === "number" && Number.isFinite(end) && end >= start
                ? end
                : null,
          },
        ];
      });
      const completeTiming =
        textParts.length > 0 &&
        timingSpans.length === textParts.length &&
        timingSpans.every((span) => span.end != null);
      const ordered = [...timingSpans].sort((a, b) => a.start - b.start);
      let replyDuration = 0,
        previousEnd = -Infinity;
      for (const span of ordered) {
        if (span.end == null) continue;
        replyDuration += Math.max(
          0,
          span.end - Math.max(span.start, previousEnd),
        );
        previousEnd = Math.max(previousEnd, span.end);
      }
      result.push({
        ...record,
        id: `${record.id}:reply`,
        kind: "reply",
        title: "reply",
        parentCallID: record.id,
        start: ordered.length ? ordered[0].start : null,
        end: completeTiming
          ? Math.max(...timingSpans.map((span) => span.end!))
          : null,
        durationMs: completeTiming ? replyDuration : null,
        timingSpans,
        status:
          record.status === "error"
            ? "error"
            : completeTiming || info?.finish || record.status === "completed"
              ? "completed"
              : record.status,
        tokens: undefined,
        cost: undefined,
        raw: record.raw,
      });
    }
  }
  return result;
}
