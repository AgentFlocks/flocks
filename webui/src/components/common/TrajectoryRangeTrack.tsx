import { useRef, useState, type ReactNode } from "react";
export type TimeRange = { start: number; end: number };
export default function TrajectoryRangeTrack({ start, end, range, onRange, children, label }: { start: number; end: number; range: TimeRange | null; onRange: (value: TimeRange | null) => void; children: ReactNode; label: string }) {
  const drag = useRef<{ x: number; time: number } | null>(null);
  const [draft, setDraft] = useState<TimeRange | null>(null);
  const span = Math.max(1, end - start), visible = draft ?? range;
  const time = (x: number, el: HTMLElement) => { const rect = el.getBoundingClientRect(); return start + Math.max(0, Math.min(1, (x - rect.left) / Math.max(1, rect.width))) * span; };
  return <div className="relative h-14 select-none" role="group" aria-label={label}
    onPointerDown={e => {
      if (e.button !== 0 || e.shiftKey) return;
      drag.current = { x: e.clientX, time: time(e.clientX, e.currentTarget) };

    }}
    onPointerMove={e => { if (drag.current && Math.abs(e.clientX - drag.current.x) > 3) { e.currentTarget.setPointerCapture?.(e.pointerId); const v = time(e.clientX, e.currentTarget); setDraft({ start: Math.min(v, drag.current.time), end: Math.max(v, drag.current.time) }); } }}
    onPointerUp={e => { if (drag.current && Math.abs(e.clientX - drag.current.x) > 3) { const v = time(e.clientX, e.currentTarget); onRange({ start: Math.min(v, drag.current.time), end: Math.max(v, drag.current.time) }); e.preventDefault(); } drag.current = null; setDraft(null); }}
    onPointerCancel={() => { drag.current = null; setDraft(null); }}
    onContextMenu={e => { e.preventDefault(); onRange(null); }}>
    {children}
    {visible && visible.end >= start && visible.start <= end && <div className="pointer-events-none absolute inset-y-0 border-x-2 border-violet-500 bg-violet-500/15" style={{ left: `${Math.max(0, (visible.start - start) / span * 100)}%`, width: `${Math.max(0, (Math.min(end, visible.end) - Math.max(start, visible.start)) / span * 100)}%` }} />}
  </div>;
}
