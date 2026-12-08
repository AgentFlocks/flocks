import { expect, it } from "vitest";
import type { TrajectoryRecord } from "@/api/trajectory";
import { totalInputTokens, projectCalls } from "./trajectoryCalls";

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

it("flattens preprocessing, reasoning, reply and tool records without duplicate tokens", () => {
  const source = [
    record("msg1", "assistant", {
      text: "answer",
      tokens: { input: 10, output: 5, reasoning: 3 },
      raw: {
        info: { modelID: "model", providerID: "provider" },
        parts: [
          { type: "text", text: "answer", time: { start: 170, end: 180 } },
        ],
      },
    }),
    record("activity", "step-start"),
    record("thought", "reasoning", { start: 150, end: 160, text: "thinking" }),
    record("tool", "tool", { start: 190, end: 200 }),
  ];
  const original = JSON.stringify(source);
  const result = projectCalls(source);
  expect(result.map((r) => r.kind)).toEqual([
    "preprocessing",
    "reasoning",
    "reply",
    "tool",
  ]);
  expect(result.every((r) => !("parentCallID" in r))).toBe(true);
  expect(result[0].start).toBe(100);
  expect(result[0].end).toBe(150);
  expect(result[0].durationMs).toBe(50);
  expect(result[0].model).toBe("provider / model");
  expect(result.filter((r) => r.tokens)).toHaveLength(1);
  expect(JSON.stringify(source)).toBe(original);
});
it("does not use resumed model activity or the full request window as preprocessing", () => {
  const result = projectCalls([
    record("msg1", "assistant"),
    record("a", "step-start"),
    record("thought", "reasoning", { start: 120, end: 150 }),
    record("b", "step-start", { start: 1000, end: 1100 }),
  ]);
  expect(result[0].durationMs).toBe(20);
  expect(result.filter((r) => r.kind === "preprocessing")).toHaveLength(1);
});
it("does not estimate preprocessing when the first output timing is unavailable", () => {
  expect(
    projectCalls([
      record("msg1", "assistant", { text: "untimed" }),
      record("a", "step-start"),
      record("tool", "tool"),
    ])[0].durationMs,
  ).toBeNull();
  expect(
    projectCalls([record("msg1", "assistant"), record("a", "step-start")])[0]
      .end,
  ).toBeNull();
  expect(projectCalls([record("msg1", "assistant")])[0].start).toBeNull();
});
it("preserves orphan tools, errors and archived records", () => {
  expect(projectCalls([record("tool", "tool")])[0].kind).toBe("tool");
  const result = projectCalls([
    record("msg1", "assistant", { status: "error", archived: true }),
    record("a", "step-start"),
  ]);
  expect(result[0].status).toBe("error");
  expect(result[0].archived).toBe(true);
});

it("uses reply text timing instead of the enclosing model request and excludes gaps", () => {
  const projected = projectCalls([
    record("msg1", "assistant", {
      text: "answer",
      start: 1000,
      end: 9000,
      durationMs: 8000,
      raw: {
        parts: [
          { type: "text", text: "one", time: { start: 5000, end: 5500 } },
          { type: "text", text: "two", time: { start: 7000, end: 8000 } },
        ],
      },
    }),
  ]);
  const reply = projected.find((r) => r.kind === "reply")!;
  expect(reply.start).toBe(5000);
  expect(reply.end).toBe(8000);
  expect(reply.durationMs).toBe(1500);
  expect(reply.timingSpans).toHaveLength(2);
  expect(reply.status).toBe("completed");
});

it("does not fabricate reply timing from model activity when text timing is absent", () => {
  const reply = projectCalls([
    record("msg1", "assistant", { text: "answer" }),
  ]).find((r) => r.kind === "reply")!;
  expect(reply.start).toBeNull();
  expect(reply.end).toBeNull();
  expect(reply.durationMs).toBeNull();
  expect(reply.timingSpans).toEqual([]);
});

it("renders ongoing text as a start marker without a finished span", () => {
  const reply = projectCalls([
    record("msg1", "assistant", {
      text: "answer",
      status: "pending",
      raw: { parts: [{ type: "text", text: "answer", time: { start: 500 } }] },
    }),
  ]).find((r) => r.kind === "reply")!;
  expect(reply.start).toBe(500);
  expect(reply.durationMs).toBeNull();
  expect(reply.status).toBe("pending");
});

it('shows reasoning and output usage without double counting model tokens', () => {
  const result = projectCalls([
    record('msg1','assistant',{text:'answer',tokens:{input:100,output:30,reasoning:20}}),
    record('thought','reasoning',{text:'thinking'}),
  ]);
  expect(result.find(r=>r.kind==='reasoning')?.phaseUsage).toEqual({value:20,scope:'phase'});
  expect(result.find(r=>r.kind==='reply')?.phaseUsage).toEqual({value:30,scope:'phase'});
  expect(result.reduce((sum,r)=>sum+(r.tokens?.input??0)+(r.tokens?.output??0)+(r.tokens?.reasoning??0),0)).toBe(150);
});
it('labels totals shared by multiple thoughts or tool arguments as call-level usage', () => {
  const result = projectCalls([
    record('msg1','assistant',{text:'answer',tokens:{input:100,output:30,reasoning:20}}),
    record('thought1','reasoning'),record('thought2','reasoning'),record('tool','tool'),
  ]);
  expect(result.filter(r=>r.kind==='reasoning').map(r=>r.phaseUsage)).toEqual([{value:20,scope:'call'},{value:20,scope:'call'}]);
  expect(result.find(r=>r.kind==='reply')?.phaseUsage).toEqual({value:30,scope:'call'});
});
it('distinguishes absent usage from recorded zero usage', () => {
  const missing = projectCalls([record('msg1','assistant',{text:'answer'}),record('thought','reasoning')]);
  expect(missing.find(r=>r.kind==='reply')?.phaseUsage?.value).toBeNull();
  expect(missing.find(r=>r.kind==='reasoning')?.phaseUsage?.value).toBeNull();
  const zero = projectCalls([record('msg1','assistant',{text:'answer',tokens:{input:1,output:0,reasoning:0}}),record('thought','reasoning')]);
  expect(zero.find(r=>r.kind==='reply')?.phaseUsage?.value).toBe(0);
  expect(zero.find(r=>r.kind==='reasoning')?.phaseUsage?.value).toBe(0);
});

it("merges user attachments into their input without changing assistant files", () => {
  const result = projectCalls([
    record("user", "user"),
    record("uploaded", "file", { raw: { source: { root: "session-upload" } } }),
    record("inline", "file", { raw: { url: "data:image/png;base64,AA==" } }),
    record("reference", "file", { raw: { url: "file:///reference.txt" } }),
    record("generated", "file", { messageID: "assistant", raw: { source: { root: "session-upload" } } }),
  ]);
  expect(result.find((r) => r.kind === "user")?.attachments?.map((r) => r.id)).toEqual(["uploaded", "inline", "reference"]);
  expect(result.map((r) => r.id)).toEqual(["user", "generated"]);
});

it("counts cache reads and writes as part of total prompt input", () => {
  expect(totalInputTokens({ input: 612197, output: 0, reasoning: 0, cache: { read: 4922240, write: 0 } })).toBe(5534437);
  expect(totalInputTokens({ input: 100, output: 0, reasoning: 0, cache: { read: 400, write: 50 } })).toBe(550);
  expect(totalInputTokens({ input: 100, output: 0, reasoning: 0 })).toBe(100);
  expect(totalInputTokens(undefined)).toBe(0);
});

it("keeps failure after reasoning visible without marking completed preprocessing as failed", () => {
  const error = { name: "APIError", message: "stream failed" };
  const result = projectCalls([
    record("msg1", "assistant", { status: "error", error, input: { messages: ["original"] } }),
    record("step", "step-start"),
    record("thought", "reasoning", { start: 150 }),
  ]);
  expect(result.find(r => r.kind === "preprocessing")?.status).toBe("completed");
  expect(result.filter(r => r.status === "error").map(r => r.kind)).toEqual(["model-error"]);
  expect(result.find(r => r.kind === "model-error")?.error).toEqual(error);
  expect(result.find(r => r.kind === "preprocessing")?.input).toEqual({ messages: ["original"] });
  expect(result.find(r => r.kind === "model-error")?.tokens).toBeUndefined();
});

it("preserves waiting, pre-output failure, and interrupted reply states", () => {
  expect(projectCalls([record("m", "assistant", { status: "pending" })])[0].status).toBe("pending");
  expect(projectCalls([record("m", "assistant", { status: "error", error: { name: "MessageAbortedError" } })])[0].status).toBe("error");
  const rows = projectCalls([record("m", "assistant", { status: "error", text: "partial reply", error: { message: "cancelled" } })]);
  expect(rows.find(r => r.kind === "reply")?.status).toBe("error");
  expect(rows.find(r => r.kind === "reply")?.error).toEqual({ message: "cancelled" });
});

it("uses recorded first content and excludes synchronous tool waits from generation time", () => {
 const rows=projectCalls([
  record("m","assistant",{modelTiming:{requestStart:1000,firstOutput:2000,lastOutput:51000,finished:true}}),
  record("step1","step-start",{start:1000,end:5000}),
  record("step2","step-start",{start:50000,end:52000}),
 ]);
 expect(rows[0].ttftMs).toBe(1000);expect(rows[0].generationMs).toBe(4000);
 expect(projectCalls([record("m","assistant")])[0].ttftMs).toBeNull();
});

it("uses the final request start and timing after a failed attempt", () => {
  const result = projectCalls([
    record("msg1", "assistant", { status: "completed", modelTiming: {
      requestStart: 3000, firstOutput: 3500, lastOutput: 4500, finished: true,
    }, requestRef: {messageID: "msg1", partID: "retry"} }),
    record("failed", "step-start", {start: 1000, end: 2000}),
    record("retry", "step-start", {start: 3000, end: 5000}),
  ]);
  expect(result[0]).toMatchObject({start: 3000, end: 3500, durationMs: 500, ttftMs: 500, generationMs: 1000, requestRef: {partID: "retry"}});
});
