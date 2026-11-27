import type { TrajectoryRecord } from "@/api/trajectory";

export interface CallRecord extends TrajectoryRecord {
  parentCallID?: string;
  model?: string;
  childCount?: number;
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
      if (!calls.has(record.messageID)) result.push({ ...record });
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
        related.filter((r) => !["step-start", "step-finish"].includes(r.kind))
          .length + (record.text ? 1 : 0),
      raw: {
        message: record.raw,
        activity: related
          .filter((r) => ["step-start", "step-finish"].includes(r.kind))
          .map((r) => r.raw),
      },
    });
    result.push(
      ...related
        .filter((r) => !["step-start", "step-finish"].includes(r.kind))
        .map((r) => ({ ...r, parentCallID: record.id })),
    );
    if (record.text)
      result.push({
        ...record,
        id: `${record.id}:reply`,
        kind: "reply",
        title: "reply",
        parentCallID: record.id,
        tokens: undefined,
        cost: undefined,
        raw: record.raw,
      });
  }
  return result;
}
