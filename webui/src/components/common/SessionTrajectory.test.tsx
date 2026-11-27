import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { getTrajectory, type TrajectoryPage } from "@/api/trajectory";
import { TrajectoryDialog } from "./SessionTrajectory";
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
  HTMLDialogElement.prototype.showModal = function () {
    this.setAttribute("open", "");
  };
  HTMLElement.prototype.scrollTo = vi.fn();
});
afterEach(() => vi.clearAllMocks());
it("searches folded tool inputs, opens details and preserves raw payloads", async () => {
  render(<TrajectoryDialog sessionId="ses_1" onClose={vi.fn()} />);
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
  render(<TrajectoryDialog sessionId="ses_1" onClose={vi.fn()} />);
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
  render(<TrajectoryDialog sessionId="ses_1" onClose={vi.fn()} />);
  expect(await screen.findByRole("alert")).toHaveTextContent("network offline");
  fireEvent.click(screen.getByLabelText("trajectory.refresh"));
  await screen.findByText("test_tool");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
