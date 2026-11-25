import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

/** One setting of the preferences card: what it is on the left, its control on the right. */
export function PreferenceRow({
  icon: Icon,
  title,
  description,
  details,
  children,
}: {
  icon: LucideIcon;
  title: string;
  description: string;
  /** Shown under the description: a status, a command to run. */
  details?: ReactNode;
  children: ReactNode;
}) {
  return (
    <section className="flex-col border-b border-zinc-200 py-6 last:border-b-0 dark:border-zinc-800 flex gap-4 md:grid md:grid-cols-[minmax(0,1fr)_20rem] md:items-center md:gap-8">
      <div className="flex min-w-0 items-start gap-3">
        <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-zinc-100 text-zinc-500 dark:bg-zinc-900 dark:text-zinc-400 shrink-0">
          <Icon aria-hidden="true" className="h-5 w-5" />
        </span>
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-zinc-950 dark:text-zinc-100">{title}</h3>
          <p className="mt-1 text-sm text-zinc-500 dark:text-zinc-400">{description}</p>
          {details}
        </div>
      </div>
      <div className="flex w-full justify-start md:justify-end">
        {children}
      </div>
    </section>
  );
}

export function PreferenceSwitch({
  checked,
  disabled,
  unavailable = false,
  label,
  onChange,
}: {
  checked: boolean;
  /** Not usable right now: loading or saving, or `unavailable`. */
  disabled: boolean;
  /** Disabled because it cannot be used here, not because something is in progress. */
  unavailable?: boolean;
  label: string;
  onChange: () => void;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={onChange}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors focus:outline-none focus-visible:ring-2 focus-visible:ring-zinc-400 focus-visible:ring-offset-2 disabled:opacity-60 ${
        unavailable ? 'disabled:cursor-not-allowed' : 'disabled:cursor-wait'
      } ${
        checked ? 'bg-zinc-950 dark:bg-zinc-100' : 'bg-zinc-300 dark:bg-zinc-700'
      }`}
    >
      <span
        className={`pointer-events-none inline-block h-5 w-5 rounded-full bg-white shadow transition-transform dark:bg-zinc-950 ${
          checked ? 'translate-x-5' : 'translate-x-0.5'
        }`}
      />
    </button>
  );
}
