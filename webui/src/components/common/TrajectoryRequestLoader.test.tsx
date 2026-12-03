import { fireEvent, render, screen, cleanup, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { getTrajectoryRequest, type TrajectoryRecord } from "@/api/trajectory";
import TrajectoryRequestLoader from "./TrajectoryRequestLoader";
vi.mock("react-i18next", () => ({useTranslation:()=>({t:(s:string)=>s})}));
vi.mock("@/api/trajectory", () => ({getTrajectoryRequest: vi.fn()}));
afterEach(() => { cleanup(); vi.clearAllMocks(); });
const row = (partID: string) => ({requestRef:{messageID:"m",partID}} as TrajectoryRecord);
it("loads selected input once despite polling and previous input only for changes", async () => {
 vi.mocked(getTrajectoryRequest).mockImplementation(async (_s, ref) => ({version:1,payload:{messages:[{role:"system",content:ref.partID}]}}));
 const {rerender} = render(<TrajectoryRequestLoader sessionID="s" record={row("new prompt")} previous={row("old prompt")} />);
 await screen.findByText(/new prompt/, {selector:"pre"});
 rerender(<TrajectoryRequestLoader sessionID="s" record={row("new prompt")} previous={row("old prompt")} />);
 expect(getTrajectoryRequest).toHaveBeenCalledTimes(1);
 fireEvent.click(screen.getByRole("button",{name:"trajectory.request_changes"}));
 await screen.findByText(/old prompt/, {selector:"pre"});
 expect(getTrajectoryRequest).toHaveBeenCalledTimes(2);
});
it("shows fetch failure and supports retry", async () => {
 vi.mocked(getTrajectoryRequest).mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({version:1,payload:{messages:[]}});
 render(<TrajectoryRequestLoader sessionID="s" record={row("new")} />);
 await screen.findByRole("alert");
 fireEvent.click(screen.getByRole("button",{name:"trajectory.refresh"}));
 await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
 expect(getTrajectoryRequest).toHaveBeenCalledTimes(2);
});
it("retries only the failed comparison and keeps the loaded current snapshot", async () => {
 let previousAttempts = 0;
 vi.mocked(getTrajectoryRequest).mockImplementation(async (_s, ref) => {
   if (ref.partID === "old" && previousAttempts++ === 0) throw new Error("comparison offline");
   return {version:1,payload:{messages:[{role:"system",content:ref.partID}]}};
 });
 render(<TrajectoryRequestLoader sessionID="s" record={row("current")} previous={row("old")} />);
 await screen.findByText(/current/, {selector:"pre"});
 fireEvent.click(screen.getByRole("button",{name:"trajectory.request_changes"}));
 await screen.findByRole("alert");
 fireEvent.click(screen.getByRole("button",{name:"trajectory.refresh"}));
 await screen.findByText(/old/, {selector:"pre"});
 expect(vi.mocked(getTrajectoryRequest).mock.calls.map(call => call[1].partID)).toEqual(["current", "old", "old"]);
});
