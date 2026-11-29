import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { getTrajectory, type TrajectoryPage } from "@/api/trajectory";
import SessionTrajectory from "./SessionTrajectory";
vi.mock("@/api/trajectory", () => ({ getTrajectory: vi.fn() }));
vi.mock("react-i18next", () => ({
  useTranslation: () => ({
    t: (key: string, options?: { defaultValue?: string }) =>
      options?.defaultValue ?? key,
  }),
}));
vi.mock("@tanstack/react-virtual", () => ({
  useVirtualizer: ({ count }: { count: number }) => ({
    getTotalSize: () => count * 68,
    getVirtualItems: () =>
      Array.from({ length: count }, (_, index) => ({
        index,
        start: index * 68,
      })),
    measureElement: vi.fn(),
    scrollToIndex: vi.fn(),
  }),
}));
const page: TrajectoryPage = {
  sessionID: "ses_1",
  hasOlder: true,
  before: "msg_1",
  hasNewer: false,
  messageCount: 1,
  records: [
    {
      id: "prt_1",
      sessionID: "ses_1",
      messageID: "msg_1",
      turnID: "msg_user",
      kind: "tool",
      title: "test_tool",
      text: "",
      status: "error",
      archived: false,
      start: 1000,
      end: 1500,
      durationMs: 500,
      input: { needle: "hidden input" },
      error: "exact error\n",
      raw: { raw: true },
    },
  ],
};
beforeEach(() => {
  vi.mocked(getTrajectory).mockResolvedValue(page);
  HTMLElement.prototype.scrollTo = vi.fn();
});
afterEach(() => vi.clearAllMocks());
it("searches folded tool inputs, opens details and preserves raw payloads", async () => {
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("test_tool");
  fireEvent.click(screen.getByText("trajectory.collapse"));
  expect(screen.queryByText("test_tool")).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "needle" },
  });
  fireEvent.click(screen.getByText("test_tool"));
  expect(screen.getByText(/"needle": "hidden input"/)).toBeInTheDocument();
  fireEvent.click(screen.getByText("trajectory.raw"));
  expect(screen.getByText(/"raw": true/)).toBeInTheDocument();
});
it("paginates older history and returns to live latest page", async () => {
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("test_tool");
  fireEvent.click(screen.getByText("trajectory.older"));
  await waitFor(() =>
    expect(getTrajectory).toHaveBeenLastCalledWith(
      "ses_1",
      "msg_1",
      expect.any(AbortSignal),
    ),
  );
  expect(screen.getByLabelText("trajectory.live")).toBeDisabled();
  await screen.findByText("test_tool");
  fireEvent.click(screen.getByText("trajectory.latest"));
  await waitFor(() =>
    expect(getTrajectory).toHaveBeenLastCalledWith(
      "ses_1",
      undefined,
      expect.any(AbortSignal),
    ),
  );
});
it("shows request failures and retries without hiding the error", async () => {
  vi.mocked(getTrajectory).mockRejectedValueOnce(new Error("network offline"));
  render(<SessionTrajectory sessionId="ses_1" />);
  expect(await screen.findByRole("alert")).toHaveTextContent("network offline");
  fireEvent.click(screen.getByLabelText("trajectory.refresh"));
  await screen.findByText("test_tool");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

it("shows flat model phases and no model expansion controls", async () => {
  const base = page.records[0];
  vi.mocked(getTrajectory).mockResolvedValue({
    ...page,
    records: [
      {
        ...base,
        id: "msg_1",
        kind: "assistant",
        title: "assistant",
        status: "completed",
        error: undefined,
        text: "final answer",
        raw: {
          info: { modelID: "test-model" },
          parts: [
            {
              type: "text",
              text: "final answer",
              time: { start: 1400, end: 1500 },
            },
          ],
        },
      },
      {
        ...base,
        id: "marker",
        kind: "step-start",
        title: "step-start",
        error: undefined,
      },
      {
        ...base,
        id: "thought",
        kind: "reasoning",
        title: "reasoning",
        start: 1200,
        end: 1300,
        text: "unique thought content",
        error: undefined,
      },
      { ...base, id: "peer-tool", title: "independent_tool" },
    ],
  });
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("unique thought content");
  expect(screen.getByText("final answer")).toBeVisible();
  expect(screen.getByText("independent_tool")).toBeVisible();
  expect(
    screen.queryByLabelText("trajectory.toggleCall"),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByRole("button", { name: "trajectory.collapseCalls" }),
  ).not.toBeInTheDocument();
  expect(
    screen.getByText("reasoning", { selector: "span" }).closest("button")
      ?.parentElement,
  ).not.toHaveClass("ml-12");
  fireEvent.click(screen.getByText("preprocessing", { selector: "span" }));
  expect(screen.getByRole("heading", { name: "preprocessing" })).toBeVisible();
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "unique thought" },
  });
  expect(screen.getByText("unique thought content")).toBeVisible();
  expect(
    screen.queryByText("preprocessing", { selector: "span" }),
  ).not.toBeInTheDocument();
});

it("shows reply text intervals on the timeline and opens the reply inspector", async () => {
  const base = page.records[0];
  vi.mocked(getTrajectory).mockResolvedValue({
    ...page,
    records: [
      {
        ...base,
        id: "msg_1",
        kind: "assistant",
        title: "assistant",
        status: "pending",
        error: undefined,
        input: undefined,
        text: "final answer",
        raw: {
          info: { modelID: "model" },
          parts: [
            {
              type: "text",
              text: "final answer",
              time: { start: 1200, end: 1500 },
            },
          ],
        },
      },
      {
        ...base,
        id: "marker",
        kind: "step-start",
        title: "step-start",
        error: undefined,
        input: undefined,
      },
    ],
  });
  render(<SessionTrajectory sessionId="ses_1" />);
  const replySpan = await screen.findByRole("button", { name: "reply 300 ms" });
  expect(replySpan).toHaveClass("bg-violet-500");
  fireEvent.click(replySpan);
  expect(screen.getByRole("heading", { name: "reply" })).toBeVisible();
  expect(screen.getByText("final answer", { selector: "pre" })).toBeVisible();
});

it("summarizes canonical model tokens once across phases and filters", async () => {
  vi.mocked(getTrajectory).mockResolvedValue({ ...page, records: [
    ...page.records,
    { ...page.records[0], id: "model", messageID: "model", kind: "assistant", title: "assistant", text: "answer", tokens: { input: 100, output: 20, reasoning: 30, cache: { read: 400, write: 50 } } },
    { ...page.records[0], id: "thought", messageID: "model", kind: "reasoning", title: "reasoning" },
  ] });
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("trajectory.inputTokens 550（trajectory.cacheTokens 400）");
  expect(screen.getByText("trajectory.outputTokens 50（trajectory.summaryReasoning 30 · trajectory.summaryReply 20）")).toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox"), { target: { value: "no match" } });
  expect(screen.getByText("trajectory.inputTokens 550（trajectory.cacheTokens 400）")).toBeInTheDocument();
});

it("keeps timeline geometry and dims unmatched events when filtering types", async () => {
  vi.mocked(getTrajectory).mockResolvedValue({ ...page, records: [
    ...page.records,
    { ...page.records[0], id: "thought", kind: "reasoning", title: "reasoning", status: "recorded", text: "thinking", start: 500, end: 900, durationMs: 400 },
  ] });
  render(<SessionTrajectory sessionId="ses_1" />);
  const thought = await screen.findByRole("button", { name: "reasoning 400 ms" });
  const tool = screen.getByRole("button", { name: "test_tool 500 ms" });
  const thoughtPosition = thought.getAttribute("style");
  const toolPosition = tool.getAttribute("style");
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "tool" } });
  expect(thought).toHaveClass("bg-zinc-300", "opacity-40");
  expect(thought.getAttribute("style")).toBe(thoughtPosition);
  expect(tool.getAttribute("style")).toBe(toolPosition);
  expect(tool).toHaveClass("bg-red-500");
  expect(screen.queryByText("thinking")).not.toBeInTheDocument();
  fireEvent.click(thought);
  expect(screen.getByRole("heading", { name: "reasoning" })).toBeVisible();
  fireEvent.change(screen.getByRole("combobox"), { target: { value: "all" } });
  expect(thought).toHaveClass("bg-amber-500");
  expect(thought).not.toHaveClass("opacity-40");
});

it("shows model failures without a reply in failed-only mode and preserves flat input details", async () => {
  const base = page.records[0];
  vi.mocked(getTrajectory).mockResolvedValue({ ...page, records: [
    { ...base, id: "model", kind: "assistant", title: "assistant", status: "error", error: { message: "model disconnected" }, input: { payload: { messages: [{ role: "user", content: "captured request" }] } } },
    { ...base, id: "step", kind: "step-start", title: "step-start" },
    { ...base, id: "thought", kind: "reasoning", title: "reasoning", status: "recorded", start: 1100, text: "partial reasoning" },
  ] });
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("preprocessing", { selector: "span" });
  fireEvent.click(screen.getByText("preprocessing", { selector: "span" }));
  expect(screen.getByText(/captured request/, { selector: "pre" })).toBeVisible();
  fireEvent.click(screen.getByLabelText("trajectory.errors"));
  fireEvent.click(screen.getByText("model-error", { selector: "span" }));
  expect(screen.getByRole("heading", { name: "model-error" })).toBeVisible();
  expect(screen.getByText(/model disconnected/, { selector: "pre" })).toBeVisible();
});

it("zooms the timeline and scopes records to a selected segment without removing overview events", async () => {
  vi.mocked(getTrajectory).mockResolvedValue({ ...page, records: [page.records[0], { ...page.records[0], id:"other", title:"later_tool", start:20000,end:21000 }] });
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("later_tool");
  const overview=screen.getByLabelText("trajectory.overview");
  const width=(overview.firstElementChild as HTMLElement).style.width;
  fireEvent.click(screen.getByRole("button",{name:"trajectory.zoomIn"}));
  expect(parseFloat((overview.firstElementChild as HTMLElement).style.width)).toBeGreaterThan(parseFloat(width));
  fireEvent.click(screen.getByRole("button",{name:"trajectory.activitySegment 1"}));
  expect(screen.queryByText("later_tool")).not.toBeInTheDocument();
  expect(screen.getByRole("button",{name:/later_tool/})).toBeVisible();
  fireEvent.click(screen.getByRole("button",{name:"trajectory.resetTimeline"}));
  expect(screen.getByText("later_tool")).toBeVisible();
});
it("keeps timeline listeners stable and preserves zoom through pagination", async () => {
  const observe = vi.fn(), disconnect = vi.fn();
  vi.stubGlobal("ResizeObserver", class { observe = observe; disconnect = disconnect; });
  const { unmount } = render(<SessionTrajectory sessionId="ses_1" />);
  try {
    await screen.findByText("test_tool");
    const track = screen.getByLabelText("trajectory.overview");
    const remove = vi.spyOn(track, "removeEventListener");
    fireEvent.click(screen.getByRole("button", { name: "trajectory.zoomIn" }));
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "needle" } });
    expect(observe).toHaveBeenCalledTimes(1);
    expect(disconnect).not.toHaveBeenCalled();
    expect(screen.getByText("150%")).toBeVisible();
    fireEvent.click(screen.getByRole("button", { name: "trajectory.older" }));
    await waitFor(() => expect(observe).toHaveBeenCalledTimes(2));
    expect(remove).toHaveBeenCalledWith("wheel", expect.any(Function));
    expect(screen.getByText("150%")).toBeVisible();
    unmount();
    expect(disconnect).toHaveBeenCalledTimes(2);
  } finally {
    unmount();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  }
});
