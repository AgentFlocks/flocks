import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import TrajectoryRequest from "./TrajectoryRequest";
vi.mock("react-i18next", () => ({useTranslation:()=>({t:(s:string)=>s})}));
afterEach(cleanup);
const snapshot = (text:string) => ({version:1,payload:{messages:[{role:"system",content:text},{role:"user",content:"question"}],tools:[{name:"bash"}],options:{temperature:0.5}}});
it("shows prompts and tool schemas and before/after prompt changes", () => {
 render(<TrajectoryRequest input={snapshot("new rules")} previous={snapshot("old rules")} />);
 expect(screen.getByText(/new rules/, {selector:"pre"})).toBeVisible();
 fireEvent.click(screen.getByRole("button",{name:"trajectory.request_tools"}));
 expect(screen.getByText(/bash/,{selector:"pre"})).toBeVisible();
 fireEvent.click(screen.getByRole("button",{name:"trajectory.request_changes"}));
 expect(screen.getByText(/old rules/,{selector:"pre"})).toBeVisible();
 expect(screen.getByText(/new rules/,{selector:"pre"})).toBeVisible();
});
it("does not claim a comparison without complete previous evidence", () => {
 render(<TrajectoryRequest input={snapshot("new")} previous={{...snapshot("old"),truncated:true}} />);
 fireEvent.click(screen.getByRole("button",{name:"trajectory.request_changes"}));
 expect(screen.getByText("trajectory.comparisonMissing")).toBeVisible();
 expect(screen.queryByText("trajectory.beforeChange")).not.toBeInTheDocument();
});
