/**
 * The v0.5 prototype's controls as Tailwind classes (dev's palette, so the
 * `.dark` table in styles/index.css covers them): .btn and its sizes, the
 * radio cards, the banners and the form fields of the plugin rules' screens.
 */

const BTN_BASE =
  'inline-flex items-center justify-center whitespace-nowrap border font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-50';

/** .btn: 7px 12px, radius 8, 13px. */
export const BTN = `${BTN_BASE} gap-1.5 rounded-lg border-gray-300 bg-white px-3 py-[7px] text-[13px] text-slate-900 hover:bg-slate-100`;
/** .btn.btn-primary: the red action. */
export const BTN_PRIMARY = `${BTN_BASE} gap-1.5 rounded-lg border-red-600 bg-red-600 px-3 py-[7px] text-[13px] text-white hover:border-red-700 hover:bg-red-700`;
/** .btn-sm. */
export const BTN_SM = `${BTN_BASE} gap-[5px] rounded-md border-gray-300 bg-white px-[9px] py-1 text-xs text-slate-900 hover:bg-slate-100`;
export const BTN_SM_PRIMARY = `${BTN_BASE} gap-[5px] rounded-md border-red-600 bg-red-600 px-[9px] py-1 text-xs text-white hover:border-red-700 hover:bg-red-700`;
/** .btn-xs: the row buttons. */
export const BTN_XS = `${BTN_BASE} gap-1 rounded-md border-gray-200 bg-white px-2 py-[3px] text-xs text-slate-900 hover:bg-slate-100`;
export const BTN_XS_PRIMARY = `${BTN_BASE} gap-1 rounded-md border-red-600 bg-red-600 px-2 py-[3px] text-xs text-white hover:border-red-700 hover:bg-red-700`;
/** .btn-xs.btn-danger-ghost: 卸载, 撤销. */
export const BTN_XS_DANGER = `${BTN_BASE} gap-1 rounded-md border-gray-200 bg-white px-2 py-[3px] text-xs text-red-600 hover:border-red-200 hover:bg-red-50`;
/** .btn-xs.btn-ghost: 清空选择. */
export const BTN_XS_GHOST = `${BTN_BASE} gap-1 rounded-md border-transparent bg-transparent px-2 py-[3px] text-xs text-slate-600 hover:bg-slate-100 hover:text-slate-900`;
/** .icon-btn: 34px square, the close buttons. */
export const ICON_BTN =
  'relative inline-flex h-[34px] w-[34px] shrink-0 items-center justify-center rounded-lg text-slate-600 transition-colors hover:bg-slate-100 hover:text-slate-900';

/** .field-label / .field-hint. */
export const FIELD_LABEL = 'mb-1.5 block text-[13px] font-medium text-slate-900';
export const FIELD_HINT = 'mt-1 text-xs text-slate-500';
/** .select-input / .textarea-input. */
export const INPUT =
  'rounded-lg border border-gray-300 bg-white px-[11px] py-[7px] text-[13.5px] text-slate-900 outline-none transition-shadow focus:border-slate-400 focus:ring-[3px] focus:ring-slate-400/15';
/** The drawer's inline level select. */
export const INPUT_SM =
  'rounded-lg border border-gray-300 bg-white px-2 py-1 text-xs text-slate-900 outline-none focus:border-slate-400 focus:ring-[3px] focus:ring-slate-400/15 disabled:opacity-60';

/** .radio-card: picked in slate-900 on slate-50. */
export function radioCard(selected: boolean, disabled = false): string {
  const tone = selected ? 'border-slate-900 bg-slate-50 dark:border-slate-300' : 'border-gray-200 bg-white hover:bg-slate-50';
  return `flex items-start gap-2.5 rounded-[10px] border px-3.5 py-3 text-[13px] text-slate-900 transition-colors ${tone} ${disabled ? 'cursor-not-allowed opacity-55' : 'cursor-pointer'}`;
}
export const RADIO_INPUT = 'mt-[3px] shrink-0 accent-red-600';

/** .check-chip. */
export function checkChip(checked: boolean): string {
  return `flex cursor-pointer items-center gap-2 rounded-lg border px-2.5 py-2 text-[13px] text-slate-900 transition-colors ${checked ? 'border-slate-900 bg-slate-50 font-medium dark:border-slate-300' : 'border-gray-200 bg-white hover:bg-slate-50'}`;
}

/** .info-banner and its amber variant; <strong> inside is slate-900. */
export const INFO_BANNER =
  'mb-3.5 block rounded-[10px] border border-gray-200 bg-slate-50 px-3.5 py-[11px] text-[13px] leading-[1.55] text-slate-600 [&_strong]:font-medium [&_strong]:text-slate-900';
export const INFO_BANNER_AMBER =
  'block rounded-[10px] border border-amber-200 bg-amber-50 px-3.5 py-[11px] text-[13px] leading-[1.55] text-slate-900 [&_strong]:font-medium';

/** .json-box. */
export const JSON_BOX =
  'm-0 overflow-x-auto whitespace-pre rounded-[10px] border border-gray-200 bg-slate-50 p-3.5 font-mono text-xs leading-relaxed text-slate-900';
