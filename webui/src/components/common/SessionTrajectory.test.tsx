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

it("folds model-call children and searches their content without showing timing rows", async () => {
  const base = page.records[0];
  vi.mocked(getTrajectory).mockResolvedValueOnce({
    ...page,
    records: [
      {
        ...base,
        id: "msg_1",
        kind: "assistant",
        title: "assistant",
        status: "completed",
        error: undefined,
        input: undefined,
        text: "",
        raw: { info: { modelID: "test-model" } },
      },
      {
        ...base,
        id: "marker",
        kind: "step-start",
        title: "step-start",
        error: undefined,
        input: undefined,
      },
      {
        ...base,
        id: "thought",
        kind: "reasoning",
        title: "reasoning",
        error: undefined,
        input: undefined,
        text: "unique thought content",
      },
      { ...base, id: "peer-tool", title: "independent_tool" },
    ],
  });
  render(<SessionTrajectory sessionId="ses_1" />);
  await screen.findByText("unique thought content");
  expect(screen.queryByText("step-start")).not.toBeInTheDocument();
  expect(screen.queryByText("assistant")).not.toBeInTheDocument();
  const collapseCalls = screen.getByRole("button", { name: "trajectory.collapseCalls" });
  const collapseTurns = screen.getByRole("button", { name: "trajectory.collapse" });
  expect(collapseCalls.compareDocumentPosition(collapseTurns) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
  fireEvent.click(collapseCalls);
  expect(screen.queryByText("unique thought content")).not.toBeInTheDocument();
  expect(screen.getByText("independent_tool")).toBeVisible();
  fireEvent.click(screen.getByRole("button", { name: "trajectory.expandCalls" }));
  expect(screen.getByText("unique thought content")).toBeVisible();
  fireEvent.click(screen.getByLabelText("trajectory.toggleCall"));
  expect(screen.queryByText("unique thought content")).not.toBeInTheDocument();
  expect(screen.getByText("independent_tool")).toBeVisible();
  fireEvent.click(screen.getByText("model-call", { selector: "span" }));
  expect(screen.getByRole("heading", { name: "model-call" })).toBeVisible();
  expect(screen.getByText("unique thought content")).toBeVisible();
  expect(screen.getByLabelText("trajectory.toggleCall")).toHaveAttribute("aria-expanded", "true");
  // Selecting the row again keeps its content open; the dedicated control folds it.
  fireEvent.click(screen.getByText("model-call", { selector: "span" }));
  expect(screen.getByText("unique thought content")).toBeVisible();
  fireEvent.click(screen.getByLabelText("trajectory.toggleCall"));
  expect(screen.queryByText("unique thought content")).not.toBeInTheDocument();
  fireEvent.change(screen.getByRole("searchbox"), {
    target: { value: "unique thought" },
  });
  expect(screen.getByText("unique thought content")).toBeInTheDocument();
  expect(
    screen.getByText("model-call", { selector: "span" }),
  ).toBeInTheDocument();
});

it('shows reply text intervals on the timeline and opens the reply inspector', async () => {
  const base = page.records[0];
  vi.mocked(getTrajectory).mockResolvedValue({ ...page, records: [
    { ...base, id: 'msg_1', kind: 'assistant', title: 'assistant', status: 'pending', error: undefined, input: undefined,
      text: 'final answer', raw: { info: { modelID: 'model' }, parts: [{ type: 'text', text: 'final answer', time: { start: 1200, end: 1500 } }] } },
    { ...base, id: 'marker', kind: 'step-start', title: 'step-start', error: undefined, input: undefined },
  ] });
  render(<SessionTrajectory sessionId="ses_1" />);
  const replySpan = await screen.findByRole('button', { name: 'reply 300 ms' });
  expect(replySpan).toHaveClass('bg-violet-500');
  fireEvent.click(replySpan);
  expect(screen.getByRole('heading', {name:'reply'})).toBeVisible();
  expect(screen.getByText('final answer', {selector:'pre'})).toBeVisible();
});
