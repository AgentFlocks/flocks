import { describe, expect, it } from "vitest";
import type { TrajectoryRecord } from "@/api/trajectory";
import { trajectorySegments, elapsedLabel } from "./trajectoryTimeline";

const record = (
  id: string,
  start: number | null,
  end: number | null,
): TrajectoryRecord => ({
  id,
  start,
  end,
  sessionID: "ses",
  messageID: id,
  turnID: "turn",
  kind: "tool",
  title: id,
  text: "",
  status: end == null ? "running" : "completed",
  archived: false,
  durationMs: start != null && end != null ? end - start : null,
  raw: {},
});

describe("trajectory activity segments", () => {
  it("removes long idle time while preserving real clock bounds and input order", () => {
    const input = [
      record("late", 3600000, 3605000),
      record("early", 1000, 3000),
    ];
    const segments = trajectorySegments(input);
    expect(
      segments.map(({ start, end, gapBeforeMs }) => ({
        start,
        end,
        gapBeforeMs,
      })),
    ).toEqual([
      { start: 1000, end: 3000, gapBeforeMs: 0 },
      { start: 3600000, end: 3605000, gapBeforeMs: 3597000 },
    ]);
    expect(input[0].id).toBe("late");
  });
  it("does not collapse overlapping calls or short pauses", () => {
    expect(
      trajectorySegments([
        record("outer", 0, 30000),
        record("nested", 1000, 2000),
        record("next", 35000, 40000),
      ]),
    ).toHaveLength(1);
  });
  it("keeps in-flight calls as start markers without inventing duration", () => {
    const segments = trajectorySegments([
      record("missing", null, null),
      record("running", 10000, null),
      record("later", 50000, 51000),
    ]);
    expect(segments[0].start).toBe(segments[0].end);
    expect(segments[1].gapBeforeMs).toBe(40000);
    expect(segments[0].records[0].durationMs).toBeNull();
  });
  it("handles invalid end times, empty and untimed history", () => {
    expect(trajectorySegments([])).toEqual([]);
    expect(trajectorySegments([record("none", null, null)])).toEqual([]);
    expect(trajectorySegments([record("bad", 2000, 1000)])[0].end).toBe(2000);
  });
  it("uses human-readable durations for long gaps", () => {
    expect(elapsedLabel(7934780)).toBe("2 h 12 min");
  });
});

it("range matching includes boundary events and ignores gaps between reply blocks", async () => {
  const { overlapsRange } = await import("./trajectoryTimeline");
  const r = { start: 100, end: 500, timingSpans: [{start:100,end:150},{start:450,end:500}] } as never;
  expect(overlapsRange(r,{start:150,end:150})).toBe(true);
  expect(overlapsRange(r,{start:200,end:300})).toBe(false);
  expect(overlapsRange({start:null,end:null} as never,{start:0,end:100})).toBe(false);
});
