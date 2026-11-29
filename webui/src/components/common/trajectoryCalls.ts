import type { TrajectoryRecord } from "@/api/trajectory";

/** Stored message input excludes cache reads and writes; display the whole prompt. */
export function totalInputTokens(tokens: TrajectoryRecord["tokens"]): number {
  return (tokens?.input ?? 0) + (tokens?.cache?.read ?? 0) + (tokens?.cache?.write ?? 0);
}

export interface CallRecord extends TrajectoryRecord {
  model?: string;
  ttftMs?: number | null;
  generationMs?: number | null;
  attachments?: TrajectoryRecord[];
  phaseUsage?: { value: number | null; scope: "phase" | "call" };
  timingSpans?: Array<{ start: number; end: number | null }>;
}

/** Flat presentation of observed model phases; canonical records remain unchanged. */
export function projectCalls(source: TrajectoryRecord[]): CallRecord[] {
  const result: CallRecord[] = [];
  const messages = new Map(
    source.filter((r) => r.kind === "assistant").map((r) => [r.messageID, r]),
  );
  const userMessages = new Set(source.filter((r) => r.kind === "user").map((r) => r.messageID));
  const reasoningCounts = new Map<string, number>();
  source
    .filter((r) => r.kind === "reasoning")
    .forEach((r) =>
      reasoningCounts.set(
        r.messageID,
        (reasoningCounts.get(r.messageID) ?? 0) + 1,
      ),
    );
  for (const record of source) {
    if (record.kind === "step-start" || record.kind === "step-finish") continue;
    if (record.kind === "file" && userMessages.has(record.messageID)) continue;
    if (record.kind === "user") {
      result.push({
        ...record,
        attachments: source.filter((r) => r.kind === "file" && r.messageID === record.messageID),
      });
      continue;
    }
    if (record.kind !== "assistant") {
      result.push({
        ...record,
        ...(record.kind === "reasoning"
          ? {
              phaseUsage: {
                value:
                  messages.get(record.messageID)?.tokens?.reasoning ?? null,
                scope:
                  (reasoningCounts.get(record.messageID) ?? 0) > 1
                    ? ("call" as const)
                    : ("phase" as const),
              },
            }
          : {}),
      });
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
    const textPartsForStart =
      (
        record.raw as {
          parts?: Array<{
            type?: string;
            text?: string;
            time?: { start?: number };
          }>;
        } | null
      )?.parts?.filter((p) => p.type === "text" && p.text) ?? [];
    const starts = activity
      .map((r) => r.start)
      .filter((v): v is number => v != null && Number.isFinite(v));
    const start = starts.length ? Math.min(...starts) : null;
    const outputs = related.filter(
      (r) => r.kind === "reasoning" || r.kind === "tool",
    );
    const outputStarts = [
      ...outputs.map((r) => r.start),
      ...textPartsForStart.map((p) => p.time?.start),
    ];
    const missingOutputTiming =
      outputs.some((r) => r.start == null) ||
      textPartsForStart.some((p) => p.time?.start == null) ||
      (Boolean(record.text) && !textPartsForStart.length);
    const observed = outputStarts.filter(
      (v): v is number =>
        typeof v === "number" &&
        Number.isFinite(v) &&
        (start == null || v >= start),
    );
    // Only the prefix before the FIRST observed output is preprocessing.
    // Resumed activity after tools and the full request window are not prefixes.
    const firstActivity = activity.find((r) => r.start === start);
    const firstOutput = observed.length ? Math.min(...observed) : null;
    const inferredEnd =
      start != null &&
      !missingOutputTiming &&
      firstOutput != null &&
      (firstActivity?.end == null || firstOutput <= firstActivity.end)
        ? firstOutput
        : null;
    const end = record.modelTiming
      ? (record.modelTiming.firstOutput != null && start != null && record.modelTiming.firstOutput >= start
          ? record.modelTiming.firstOutput : null)
      : inferredEnd;
    result.push({
      ...record,
      id: `${record.id}:preprocessing`,
      kind: "preprocessing",
      title: "preprocessing",
      text: "",
      error: end == null ? record.error : undefined,
      ttftMs: record.modelTiming?.firstOutput != null
        ? Math.max(0, record.modelTiming.firstOutput - record.modelTiming.requestStart) : null,
      generationMs: record.modelTiming?.finished && record.modelTiming.firstOutput != null && record.modelTiming.lastOutput != null && activity.length > 0 && activity.every(a => a.start != null && a.end != null)
        ? activity.reduce((sum, a) => sum + Math.max(0, Math.min(a.end!, record.modelTiming!.lastOutput!) - Math.max(a.start!, record.modelTiming!.firstOutput!)), 0) : null,
      model: [info?.providerID, info?.modelID].filter(Boolean).join(" / "),
      start,
      end,
      durationMs: start != null && end != null ? end - start : null,
      status:
        end != null
          ? "completed"
          : record.status === "error"
            ? "error"
            : record.status === "pending" ? "pending" : "recorded",
      raw: { message: record.raw, activity: activity.map((r) => r.raw) },
    });
    if (record.status === "error" && end != null && !record.text) {
      result.push({
        ...record, id: `${record.id}:error`, kind: "model-error", title: "model-error",
        text: "", input: undefined, tokens: undefined, cost: undefined,
        start: record.end, end: record.end, durationMs: null,
      });
    }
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
        phaseUsage: {
          value: record.tokens?.output ?? null,
          scope: related.some((r) => r.kind === "tool") ? "call" : "phase",
        },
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
        input: undefined,
        tokens: undefined,
        cost: undefined,
        raw: record.raw,
      });
    }
  }
  const messageOrder = new Map<string, number>();
  source.forEach((r) => {
    if (!messageOrder.has(r.messageID))
      messageOrder.set(r.messageID, messageOrder.size);
  });
  return result.sort(
    (a, b) =>
      messageOrder.get(a.messageID)! - messageOrder.get(b.messageID)! ||
      (a.kind === "preprocessing"
        ? -1
        : b.kind === "preprocessing"
          ? 1
          : (a.start ?? Infinity) - (b.start ?? Infinity)),
  );
}
