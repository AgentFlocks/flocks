import { useEffect, useRef, useState } from 'react';
import { Filter } from 'lucide-react';

/**
 * A funnel menu of checkboxes (as in the skills table header). Choices in one
 * menu are combined with OR; nothing checked means everything.
 */
export default function FilterMenu<T extends string>({ label, options, selected, onChange }: {
  label: string;
  options: Array<{ value: T; label: string }>;
  selected: T[];
  onChange: (values: T[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return undefined;
    const onPointerDown = (event: PointerEvent) => {
      if (event.target instanceof Node && ref.current?.contains(event.target)) return;
      setOpen(false);
    };
    const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') setOpen(false); };
    document.addEventListener('pointerdown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('pointerdown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  const toggle = (value: T) => {
    onChange(selected.includes(value) ? selected.filter((item) => item !== value) : [...selected, value]);
  };

  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        aria-haspopup="true"
        aria-expanded={open}
        onClick={() => setOpen((current) => !current)}
        className={`inline-flex items-center gap-1 rounded-md px-2 py-1 text-xs ${selected.length ? 'bg-red-50 font-semibold text-red-600' : 'text-gray-500 hover:bg-gray-100'}`}
      >
        {label}
        {selected.length > 0 && <span>({selected.length})</span>}
        <Filter className="h-3 w-3" aria-hidden="true" />
      </button>
      {open && (
        <div role="menu" className="absolute left-0 top-full z-30 mt-1 w-36 rounded-lg border border-gray-200 bg-white p-1.5 shadow-lg">
          {options.map((option) => (
            <label key={option.value} className="flex cursor-pointer items-center gap-2 rounded px-2 py-1.5 text-sm text-gray-700 hover:bg-gray-50">
              <input
                type="checkbox"
                className="h-3.5 w-3.5 accent-red-600"
                checked={selected.includes(option.value)}
                onChange={() => toggle(option.value)}
              />
              {option.label}
            </label>
          ))}
        </div>
      )}
    </div>
  );
}
