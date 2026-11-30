import type { TrajectoryRecord } from "@/api/trajectory";

export interface TrajectorySegment {
  start: number;
  end: number;
  gapBeforeMs: number;
  records: TrajectoryRecord[];
}

// Small pauses belong to the same activity; longer event-free periods are omitted.
export const TRAJECTORY_IDLE_GAP_MS = 5000;

export function trajectorySegments(
  records: TrajectoryRecord[],
): TrajectorySegment[] {
  const sorted = records
    .filter((r) => r.start != null && Number.isFinite(r.start))
    .map((record) => ({
      record,
      start: record.start!,
      end:
        record.end != null && Number.isFinite(record.end)
          ? Math.max(record.start!, record.end)
          : record.start!,
    }))
    .sort((a, b) => a.start - b.start);
  const segments: TrajectorySegment[] = [];
  for (const item of sorted) {
    const last = segments[segments.length - 1];
    if (!last || item.start - last.end > TRAJECTORY_IDLE_GAP_MS) {
      segments.push({
        start: item.start,
        end: item.end,
        gapBeforeMs: last ? item.start - last.end : 0,
        records: [item.record],
      });
    } else {
      last.end = Math.max(last.end, item.end);
      last.records.push(item.record);
    }
  }
  return segments;
}

export function clockLabel(timestamp: number): string {
  return new Date(timestamp).toLocaleTimeString(undefined, {
    hour12: false,
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

export function elapsedLabel(ms: number): string {
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min ${seconds % 60} s`;
  return `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}

/** Inclusive interval overlap; missing timing is not invented. */
export function overlapsRange(record: TrajectoryRecord & { timingSpans?: Array<{ start: number; end: number | null }> }, range: { start: number; end: number }): boolean {
  const spans = record.timingSpans ?? (record.start == null ? [] : [{ start: record.start, end: record.end }]);
  return spans.some(s => s.start <= range.end && (s.end ?? s.start) >= range.start);
}
