import { fireEvent, render, screen, cleanup } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import Track from "./TrajectoryRangeTrack";
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });
it("drag selects an inclusive recorded interval; ordinary click still selects its event", () => {
 vi.stubGlobal("PointerEvent", MouseEvent);
 const onRange=vi.fn(), click=vi.fn();
 render(<Track start={1000} end={2000} range={null} onRange={onRange} label="range"><button onClick={click}>event</button></Track>);
 const track=screen.getByRole("group");
 vi.spyOn(track,"getBoundingClientRect").mockReturnValue({left:0,width:100} as DOMRect);
 fireEvent.click(screen.getByRole("button"));expect(click).toHaveBeenCalledOnce();
 fireEvent.pointerDown(track,{button:0,clientX:20});fireEvent.pointerMove(track,{clientX:80});fireEvent.pointerUp(track,{clientX:80});
 expect(onRange).toHaveBeenCalledWith({start:1200,end:1800});
 fireEvent.contextMenu(track);expect(onRange).toHaveBeenLastCalledWith(null);
});
