import { expect, it } from "vitest";
import type { TrajectoryRecord } from "@/api/trajectory";
import { projectCalls } from "./trajectoryCalls";

const record = (
  id: string,
  kind: string,
  extra: Partial<TrajectoryRecord> = {},
): TrajectoryRecord => ({
  id,
  kind,
  title: kind,
  messageID: "msg1",
  sessionID: "ses1",
  turnID: "turn1",
  text: "",
  status: "recorded",
  archived: false,
  start: 100,
  end: 200,
  durationMs: 100,
  raw: {},
  ...extra,
});

it("groups reasoning and reply under model calls while keeping tools as peers", () => {
  const source = [
    record("msg1", "assistant", {
      text: "answer",
      tokens: { input: 10, output: 5, reasoning: 3 },
      raw: { info: { modelID: "model", providerID: "provider" } },
    }),
    record("activity", "step-start"),
    record("thought", "reasoning", { text: "thinking" }),
    record("tool", "tool"),
  ];
  const original = JSON.stringify(source);
  const result = projectCalls(source);
  expect(result.map((r) => r.kind)).toEqual([
    "model-call",
    "reasoning",
    "reply",
    "tool",
  ]);
  expect(
    result
      .filter((r) => r.kind === "reasoning" || r.kind === "reply")
      .every((r) => r.parentCallID === "msg1"),
  ).toBe(true);
  expect(result.find((r) => r.kind === "tool")?.parentCallID).toBeUndefined();
  expect(result[0].model).toBe("provider / model");
  expect(result[0].childCount).toBe(2);
  expect(result.filter((r) => r.tokens)).toHaveLength(1);
  expect(JSON.stringify(source)).toBe(original);
});
it("counts the union of recorded model intervals, excluding tool pauses", () => {
  const result = projectCalls([
    record("msg1", "assistant"),
    record("a", "step-start"),
    record("b", "step-start", { start: 150, end: 250 }),
    record("c", "step-start", { start: 1000, end: 1100 }),
  ]);
  expect(result[0].durationMs).toBe(250);
});
it("does not invent completion or duration for an unfinished model interval", () => {
  const result = projectCalls([
    record("msg1", "assistant", { status: "pending", end: null }),
    record("a", "step-start", { end: null, durationMs: null }),
  ]);
  expect(result[0].status).toBe("pending");
  expect(result[0].durationMs).toBeNull();
  expect(result[0].childCount).toBe(0);
});
it("keeps tool records without a loaded assistant and preserves archived and failed records", () => {
  expect(
    projectCalls([record("tool", "tool")])[0].parentCallID,
  ).toBeUndefined();
  const result = projectCalls([
    record("msg1", "assistant", { status: "error", archived: true }),
    record("a", "step-start"),
  ]);
  expect(result[0].status).toBe("error");
  expect(result[0].archived).toBe(true);
});

it('uses reply text timing instead of the enclosing model request and excludes gaps', () => {
  const projected = projectCalls([record('msg1', 'assistant', {
    text: 'answer', start: 1000, end: 9000, durationMs: 8000,
    raw: { parts: [
      { type: 'text', text: 'one', time: { start: 5000, end: 5500 } },
      { type: 'text', text: 'two', time: { start: 7000, end: 8000 } },
    ] },
  })]);
  const reply = projected.find(r => r.kind === 'reply')!;
  expect(reply.start).toBe(5000);
  expect(reply.end).toBe(8000);
  expect(reply.durationMs).toBe(1500);
  expect(reply.timingSpans).toHaveLength(2);
  expect(reply.status).toBe('completed');
});

it('does not fabricate reply timing from model activity when text timing is absent', () => {
  const reply = projectCalls([record('msg1', 'assistant', {text:'answer'})]).find(r => r.kind === 'reply')!;
  expect(reply.start).toBeNull();
  expect(reply.end).toBeNull();
  expect(reply.durationMs).toBeNull();
  expect(reply.timingSpans).toEqual([]);
});

it('renders ongoing text as a start marker without a finished span', () => {
  const reply = projectCalls([record('msg1', 'assistant', {text:'answer',status:'pending',raw:{parts:[{type:'text',text:'answer',time:{start:500}}]}})]).find(r => r.kind === 'reply')!;
  expect(reply.start).toBe(500);
  expect(reply.durationMs).toBeNull();
  expect(reply.status).toBe('pending');
});
