import { useEffect, useId, useRef, useState, type HTMLAttributes, type ReactNode } from 'react';
import { GripVertical, Pencil, Plus, Trash2, X } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import { useOptionalToast } from '@/components/common/Toast';
import { asPluginGroupList, pluginGroupAPI, type PluginGroupList, type PluginGroupScope } from '@/api/pluginGroups';
import { extractServerMessage } from '@/utils/error';
import { GroupActionCancelled, GroupMissingError, GroupSaveError, groupItemLabel, groupLabel, groupName, groupNoun, orderGroupNames, type GroupItemKind, type GroupNavEntry, type GroupNavItem, type GroupSelection } from './groupView';

const RESOURCE_MIME = 'application/x-flocks-visible-plugin';
const ORDER_MIME = 'application/x-flocks-group-order';

function readOrder(key: string): unknown {
  try { return JSON.parse(window.localStorage.getItem(key) ?? '[]'); } catch { return []; }
}

/** Only transient drag/keyboard state; no plugin membership or backend state. */
export function useGroupDrag(items: readonly GroupNavItem[], onReadOnly: (message: string) => void) {
  const { t } = useTranslation('pluginGroups');
  const [movingKey, setMovingKey] = useState<string | null>(null);
  const gestureScope = useId();
  const gestureSequence = useRef(0);
  const activeDrag = useRef<{ token: string; key: string; element: HTMLElement } | null>(null);
  const movingItem = items.find((item) => item.key === movingKey && !item.readOnlyReason) ?? null;
  useEffect(() => () => { activeDrag.current = null; }, []);
  const consumeResourceDrag = (token: string): GroupNavItem | undefined => {
    const gesture = activeDrag.current;
    activeDrag.current = null;
    if (!gesture || gesture.token !== token || !gesture.element.isConnected) return undefined;
    const item = items.find((row) => row.key === gesture.key);
    return item?.readOnlyReason ? undefined : item;
  };
  const requestMove = (key: string) => {
    const item = items.find((row) => row.key === key);
    if (!item) return;
    activeDrag.current = null;
    if (item.readOnlyReason) {
      setMovingKey(null);
      onReadOnly(item.readOnlyReason);
      return;
    }
    setMovingKey(key);
  };
  const dragProps = (key: string, options?: { allowPrimaryButton?: boolean }): HTMLAttributes<HTMLElement> => {
    const item = items.find((row) => row.key === key);
    if (!item) return {};
    return {
      // Receive the attempted gesture so readonly items can explain why it is blocked.
      draggable: true,
      tabIndex: 0,
      title: item.readOnlyReason,
      'aria-description': item.readOnlyReason,
      'aria-label': t('drag.sourceLabel', { name: item.name }),
      'aria-keyshortcuts': 'Alt+m',
      onDragStart: (event) => {
        activeDrag.current = null;
        // Do not turn text selection or native form controls into a plugin drag.
        if ((event.target as HTMLElement).closest(options?.allowPrimaryButton ? 'input, textarea, select, a' : 'button, input, textarea, select, a')) {
          event.preventDefault();
          return;
        }
        if (item.readOnlyReason) {
          event.preventDefault();
          event.stopPropagation();
          requestMove(key);
          return;
        }
        const token = `${gestureScope}-${++gestureSequence.current}`;
        activeDrag.current = { token, key, element: event.currentTarget };
        event.dataTransfer.setData(RESOURCE_MIME, token);
        event.dataTransfer.effectAllowed = 'move';
      },
      onDragEnd: () => { activeDrag.current = null; },
      onKeyDown: (event) => {
        if (event.key === 'Escape') activeDrag.current = null;
        if (event.altKey && (event.code === 'KeyM' || event.key.toLowerCase() === 'm')) {
          if ((event.target as HTMLElement).closest('input, textarea, select, [contenteditable="true"]')) return;
          event.preventDefault();
          event.stopPropagation();
          requestMove(key);
        }
      },
    };
  };
  return { dragProps, requestMove, movingItem, clearMovingItem: () => setMovingKey(null), consumeResourceDrag };
}
export type GroupDrag = ReturnType<typeof useGroupDrag>;

export interface GroupNavProps {
  preferenceKey: string;
  groups: readonly GroupNavEntry[];
  total: number;
  ungroupedCount: number;
  /** Only a successful, complete, unfiltered inventory can prove a group disappeared. */
  inventoryComplete?: boolean;
  /** Visible native inventory (current page for paged Tools), used only for moving/creation. */
  items: readonly GroupNavItem[];
  selection: GroupSelection;
  onSelect: (name: GroupSelection) => void;
  onMove: (key: string, group: string | null) => Promise<void>;
  /**
   * Paged/filtered pages can check new names against their complete native inventory.
   * Without a key (a group that starts empty) only the name is checked.
   */
  onCreate?: (key: string | null, group: string) => Promise<void>;
  /**
   * Page callbacks must load the complete original native scope before writing.
   * `false`: items a filter hid were left in the group, which then still has them.
   */
  onRename: (from: string, to: string) => Promise<boolean | void>;
  onDelete: (name: string) => Promise<boolean | void>;
  movingItem?: GroupNavItem | null;
  clearMovingItem?: () => void;
  /** Accept only a gesture started by this page's currently mounted resource. */
  consumeResourceDrag?: (token: string) => GroupNavItem | undefined;
  /** What this page groups, so messages say "智能体" or "工作流" instead of "插件". */
  itemKind?: GroupItemKind;
  /**
   * The page's own list of groups (names and order): a group can then be made
   * empty, stays when its last item is moved out, and is gone only when deleted.
   * Without it the groups are only the ones the items name, in a browser-local order.
   */
  scope?: PluginGroupScope;
  className?: string;
}

type Dialog = { kind: 'create'; key: string } | { kind: 'rename'; name: string } | null;

function GroupDialog({ titleId, onClose, busy, children }: {
  titleId: string;
  onClose: () => void;
  busy: boolean;
  children: ReactNode;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const dialog = ref.current!;
    const previousFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const nav = dialog.closest('aside');
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    // Native top-layer modality makes the background inert and traps focus.
    // The fallback keeps the same keyboard contract in DOM test environments.
    if (typeof dialog.showModal === 'function') dialog.showModal();
    else dialog.setAttribute('open', '');
    (dialog.querySelector<HTMLElement>('input, select') ?? dialog).focus();
    return () => {
      if (typeof dialog.close === 'function') dialog.close();
      document.body.style.overflow = previousOverflow;
      if (previousFocus?.isConnected) previousFocus.focus();
      else nav?.querySelector<HTMLElement>('button[aria-current="page"]')?.focus();
    };
  }, []);
  return <dialog ref={ref} aria-modal="true" aria-labelledby={titleId} tabIndex={-1}
    className="fixed inset-0 m-auto max-h-[calc(100vh-2rem)] w-[calc(100%-2rem)] max-w-md overflow-auto rounded-xl bg-white p-5 shadow-xl backdrop:bg-black/30"
    onCancel={(event) => { event.preventDefault(); if (!busy) onClose(); }}
    onKeyDown={(event) => {
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); if (!busy) onClose(); }
      if (event.key !== 'Tab') return;
      const controls = ref.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href], [tabindex="0"]');
      const first = controls?.[0];
      const last = controls?.[controls.length - 1];
      if (!first) { event.preventDefault(); ref.current?.focus(); }
      else if (event.shiftKey && (document.activeElement === first || document.activeElement === ref.current)) {
        event.preventDefault(); last?.focus();
      } else if (!event.shiftKey && (document.activeElement === last || document.activeElement === ref.current)) {
        event.preventDefault(); first.focus();
      }
    }}>{children}</dialog>;
}

/** Prop-driven native-group navigation. Only dialogs, feedback and personal order live here. */
export default function GroupNav({
  preferenceKey, groups, total, ungroupedCount, inventoryComplete = false, items, selection, onSelect,
  onMove, onCreate, onRename, onDelete, movingItem, clearMovingItem, consumeResourceDrag, itemKind = 'plugin', scope, className = '',
}: GroupNavProps) {
  const { t } = useTranslation('pluginGroups');
  const nouns = groupNoun(t, itemKind);
  const toast = useOptionalToast();
  const dialogTitleId = useId();
  const [dialog, setDialog] = useState<Dialog>(null);
  const [name, setName] = useState('');
  const [destination, setDestination] = useState('');
  const [busy, setBusy] = useState(false);
  const busyRef = useRef(false);
  const orderGesture = useRef<{ token: string; name: string; element: HTMLElement } | null>(null);
  const orderSequence = useRef(0);
  // Success/cancel feedback is a top-right toast; failures stay in place until the next action.
  const [error, setError] = useState('');
  // The server's own words behind a reworded failure, folded away under "技术详情".
  const [errorDetails, setErrorDetails] = useState('');
  // The page's stored list (scope): null until it has loaded, and if it cannot be.
  const [groupList, setGroupList] = useState<PluginGroupList | null>(null);
  const [listPending, setListPending] = useState(!!scope);
  useEffect(() => {
    setGroupList(null);
    if (!scope) { setListPending(false); return undefined; }
    let cancelled = false;
    setListPending(true);
    // Unreadable, the page goes on with the groups its items name; changes to the list stay off.
    pluginGroupAPI.get(scope).then(({ data }) => { if (!cancelled) setGroupList(asPluginGroupList(data)); }, () => undefined)
      .finally(() => { if (!cancelled) setListPending(false); });
    return () => { cancelled = true; };
  }, [scope]);
  const canKeep = !!scope && !!groupList?.editable;
  // The groups the page's items are in (as far as it shows them); the list may have more.
  const itemGroups = groups.filter((entry) => entry.count > 0 && entry.name).map((entry) => entry.name);
  const names = [...new Set([...itemGroups, ...(groupList?.groups ?? [])])];
  const storageKey = `flocks:plugin-group-order:${preferenceKey}`;
  const [personalOrder, setPersonalOrder] = useState(() => ({ key: storageKey, value: readOrder(storageKey) }));
  const saved = personalOrder.key === storageKey ? personalOrder.value : readOrder(storageKey);
  if (personalOrder.key !== storageKey) setPersonalOrder({ key: storageKey, value: saved });
  // A selected filter can have zero matches without its native group disappearing.
  const displayedNames = selection && !inventoryComplete && !names.includes(selection) ? [...names, selection] : names;
  // The stored order once the list was changed; until then the order this browser kept before there was one.
  const ordered = orderGroupNames(displayedNames, groupList?.stored ? groupList.groups : saved);
  // What each change tells the list: only the groups the items show, never a name the page has only
  // from the list, so a page still showing an older list cannot bring back one deleted or renamed elsewhere.
  const layout = ordered.filter((group) => itemGroups.includes(group));
  const editableItems = items.filter((item) => !item.readOnlyReason);
  const nameSignature = JSON.stringify(names);

  useEffect(() => {
    if (inventoryComplete && !listPending && selection && !names.includes(selection)) onSelect(null);
  }, [inventoryComplete, listPending, nameSignature, selection, onSelect]);
  // The selection now, for a delete that ends after the user picked another group meanwhile.
  // A page may show a new nav meanwhile (the tools page while it loads another group): gone,
  // this one no longer knows the selection and leaves it to that one.
  const latestSelection = useRef<GroupSelection | undefined>(selection);
  useEffect(() => { latestSelection.current = selection; }, [selection]);
  useEffect(() => () => { latestSelection.current = undefined; }, []);

  /** A change to the stored list, its answer kept; a failure said in the server's words. */
  const changeList = async (change: (scope: PluginGroupScope) => Promise<{ data: PluginGroupList }>) => {
    if (!scope || !canKeep) return;
    let answer: PluginGroupList | null;
    try {
      answer = asPluginGroupList((await change(scope)).data);
    } catch (err) {
      throw new Error(extractServerMessage(err) || t('errors.list'));
    }
    if (!answer) throw new Error(t('errors.list'));
    setGroupList(answer);
  };
  /**
   * A rename or delete of the page's items in the group, which the page loads whole first (and
   * asks before moving them): whether the group has nothing left in it then. In the page's own
   * list a group may have had none to move; a page may leave items a filter hid (false).
   */
  const pageChange = async (change: () => Promise<boolean | void>): Promise<boolean> => {
    try {
      return (await change()) !== false;
    } catch (err) {
      if (!(canKeep && err instanceof GroupMissingError)) throw err;
      return true;
    }
  };
  /** Before an item moves: keep the groups its items show, so the one it leaves stays even when empty. */
  const keepShown = async () => {
    if (!canKeep || !groupList) return;
    if (groupList.stored && layout.every((group) => groupList.groups.includes(group))) return;
    await changeList((current) => pluginGroupAPI.keep(current, layout));
  };
  const moveItem = (key: string, group: string | null) => run(async () => {
    await keepShown();
    await onMove(key, group);
  });

  useEffect(() => {
    if (movingItem) setDestination(groupName(movingItem.group));
  }, [movingItem?.key]);

  const reorder = (source: string, target: string) => {
    if (source === target || !ordered.includes(source) || !ordered.includes(target)) return;
    const next = ordered.filter((value) => value !== source);
    next.splice(ordered.indexOf(target), 0, source);
    if (scope) {
      // The page's order, for everyone: shown at once, put back if it cannot be saved.
      if (!canKeep || !groupList || busyRef.current) return;
      const before = groupList;
      setGroupList({ ...groupList, groups: next, stored: true });
      void run(async () => {
        try {
          await changeList((current) => pluginGroupAPI.reorder(current, next, layout));
        } catch (err) {
          setGroupList(before);
          throw err;
        }
      }, false, t('drag.orderPlaced'));
      return;
    }
    try { window.localStorage.setItem(storageKey, JSON.stringify(next)); } catch { /* browser-only preference */ }
    setPersonalOrder({ key: storageKey, value: next });
    toast.success(t('drag.orderPlaced'));
  };

  const run = async (action: () => Promise<void>, close = true, done = t('saved')) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError('');
    setErrorDetails('');
    try {
      await action();
      if (close) { setDialog(null); clearMovingItem?.(); }
      toast.success(done);
    } catch (err) {
      if (err instanceof GroupActionCancelled) {
        // The user just declined the confirmation; nothing else to report.
        setDialog(null);
        clearMovingItem?.();
      } else {
        setError(err instanceof Error ? err.message : String(err));
        setErrorDetails(err instanceof GroupSaveError ? err.details : '');
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  };

  const openCreate = (key = '') => { setName(''); setError(''); setErrorDetails(''); setDialog({ kind: 'create', key }); };
  const dropProps = (target?: string, orderTarget?: string): HTMLAttributes<HTMLElement> => ({
    onDragOver: (event) => {
      if (event.dataTransfer.types.includes(RESOURCE_MIME) || (orderTarget && event.dataTransfer.types.includes(ORDER_MIME))) event.preventDefault();
    },
    onDrop: (event) => {
      event.preventDefault();
      if (busy) return;
      const orderToken = event.dataTransfer.getData(ORDER_MIME);
      const orderSource = orderGesture.current;
      orderGesture.current = null;
      if (orderToken) {
        if (orderTarget && orderSource?.token === orderToken && orderSource.element.isConnected) reorder(orderSource.name, orderTarget);
        return;
      }
      // Payload alone (even a valid visible key) cannot authorize a local gesture.
      const item = consumeResourceDrag?.(event.dataTransfer.getData(RESOURCE_MIME));
      if (!item || item.readOnlyReason || !items.some((row) => row.key === item.key && !row.readOnlyReason)) return;
      if (target === undefined) openCreate(item.key);
      else void moveItem(item.key, target || null);
    },
  });

  const submit = () => {
    if (!dialog) return;
    const next = name.trim();
    setErrorDetails('');
    if (!next) { setError(t('validation.required')); return; }
    if ([...next].length > 32) { setError(t('validation.tooLong')); return; }
    if (/[\u0000-\u001f\u007f]/.test(next)) { setError(t('validation.controlChars')); return; }
    if (names.includes(next)) { setError(t('validation.duplicate')); return; }
    if (dialog.kind === 'rename') {
      const from = dialog.name;
      void run(async () => {
        // Items a filter hid stay under the old name, which then keeps its place in the list.
        if (await pageChange(() => onRename(from, next))) await changeList((current) => pluginGroupAPI.rename(current, from, next, layout));
        if (selection === from) onSelect(next);
      });
      return;
    }
    const first = dialog.key ? editableItems.find((item) => item.key === dialog.key) : undefined;
    // With the page's own list a new group may stay empty; without it, it needs its first item.
    const keepsList = canKeep && !!onCreate;
    if ((dialog.key && !first) || (!first && !keepsList)) { setError(t('validation.firstPlugin', nouns)); return; }
    void run(async () => {
      if (!keepsList) { await (onCreate ?? onMove)(first!.key, next); return; }
      // The name against all of the page's items first (a filter or a page of them may hide some),
      // then into the list, and only then the first item: the group it leaves is in the list by then.
      await onCreate!(null, next);
      await changeList((current) => pluginGroupAPI.create(current, next, layout));
      if (first) await onMove(first.key, next);
    });
  };
  const deleteGroup = (group: string) => void run(async () => {
    // The page asks first and moves the items out; one with items a filter hid stays.
    if (!await pageChange(() => onDelete(group))) return;
    await changeList((current) => pluginGroupAPI.remove(current, group, layout));
    if (latestSelection.current === group) onSelect(null);
  });

  const modalOpen = !!dialog || !!movingItem;
  // A page with its own list orders it for everyone: only those who may change it.
  const orderLocked = !!scope && !canKeep;
  const orderLockedReason = !orderLocked || listPending ? undefined : groupList ? t('readOnly.admin') : t('errors.listLoad');
  const closeModal = () => { if (!busy) { setDialog(null); clearMovingItem?.(); setError(''); setErrorDetails(''); } };
  const errorBlock = (className: string) => error && <div role="alert" className={`${className} text-xs text-red-600`}>
    <p className="whitespace-pre-wrap">{error}</p>
    {errorDetails && <details className="mt-1 text-gray-500">
      <summary className="cursor-pointer select-none">{t('errors.details')}</summary>
      <pre className="mt-1 whitespace-pre-wrap break-all font-mono text-[11px]">{errorDetails}</pre>
    </details>}
  </div>;
  const navigationButton = (value: GroupSelection, label: string, count: number) => (
    <button type="button" title={label} onClick={() => onSelect(value)} aria-pressed={selection === value} aria-current={selection === value ? 'page' : undefined}
      className={`flex min-w-0 flex-1 items-center justify-between gap-2 rounded-md px-2 py-2 text-left text-xs ${selection === value ? 'bg-slate-100 font-medium text-slate-800' : 'text-gray-600 hover:bg-gray-50'}`}>
      <span className="truncate">{label}</span><span className="tabular-nums text-gray-400">{count}</span>
    </button>
  );

  return (
    <aside className={`w-full shrink-0 md:w-52 ${className}`} aria-label={t('title')}>
      <div className="mb-2 flex items-center justify-between gap-2 px-2">
        <h2 className="text-xs font-semibold text-gray-600">{t('title')}</h2>
        <button type="button" {...dropProps()} onClick={() => openCreate()} disabled={busy || (!editableItems.length && !canKeep)}
          title={!editableItems.length && !canKeep ? t('readOnly.noEditable', nouns) : t('create')} aria-label={t('create')}
          className="rounded p-1 text-gray-500 hover:bg-gray-100 disabled:opacity-40"><Plus className="h-4 w-4" /></button>
      </div>
      {/* The drag hint only once something can be dragged; until then say there is nothing to group. */}
      <p className="mb-2 px-2 text-[11px] leading-4 text-gray-400">{editableItems.length ? t('countsDescription', nouns) : t('readOnly.noEditable', nouns)}</p>
      <nav className="space-y-0.5 max-md:max-h-48 max-md:overflow-y-auto">
        <div className="flex">{navigationButton(null, t('all'), total)}</div>
        {ordered.map((group) => {
          const entry = groups.find((row) => row.name === group) ?? { name: group, count: 0 };
          const label = groupLabel(group, t);
          // A group only the page's list has: changed only by those who may change the list.
          const listLocked = !canKeep && !!groupList?.groups.includes(group) && !(entry.count > 0);
          const editLocked = busy || !!entry.readOnlyReason || listLocked;
          const editReason = entry.readOnlyReason || (listLocked ? orderLockedReason : undefined);
          return <div key={group} className="flex items-center gap-0.5" {...dropProps(group, group)}>
            <button type="button" draggable={!orderLocked} disabled={orderLocked} aria-label={t('drag.reorderLabel', { name: label })}
              title={orderLockedReason ?? t('drag.reorderHint')} className="rounded p-0.5 text-gray-300 hover:text-gray-500 disabled:cursor-not-allowed disabled:opacity-40"
              onDragStart={(event) => {
                const token = `${dialogTitleId}-${++orderSequence.current}`;
                orderGesture.current = { token, name: group, element: event.currentTarget };
                event.dataTransfer.setData(ORDER_MIME, token);
                event.dataTransfer.effectAllowed = 'move';
              }}
              onDragEnd={() => { orderGesture.current = null; }}
              onKeyDown={(event) => {
                if (event.key === 'Escape') orderGesture.current = null;
                if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
                event.preventDefault();
                const index = ordered.indexOf(group) + (event.key === 'ArrowUp' ? -1 : 1);
                if (ordered[index]) reorder(group, ordered[index]);
              }}><GripVertical className="h-3 w-3" /></button>
            {navigationButton(group, label, entry.count)}
            <button type="button" disabled={editLocked} title={editReason || t('rename')}
              aria-label={t('renameNamed', { name: label })} onClick={() => { setName(group); setError(''); setErrorDetails(''); setDialog({ kind: 'rename', name: group }); }}
              className="rounded p-1 text-gray-400 hover:bg-gray-100 disabled:opacity-40"><Pencil className="h-3 w-3" /></button>
            <button type="button" disabled={editLocked} title={editReason || t('delete')}
              aria-label={t('deleteNamed', { name: label })} onClick={() => deleteGroup(group)}
              className="rounded p-1 text-gray-400 hover:bg-gray-100 disabled:opacity-40"><Trash2 className="h-3 w-3" /></button>
          </div>;
        })}
        <div className="flex" {...dropProps('')}>{navigationButton('', t('ungrouped'), ungroupedCount)}</div>
      </nav>
      {!modalOpen && errorBlock('mt-3 px-2')}
      {modalOpen && <GroupDialog key={dialog?.kind ?? 'move'} titleId={dialogTitleId} onClose={closeModal} busy={busy}>
          <div className="mb-3 flex items-center justify-between">
            <h3 id={dialogTitleId} className="text-sm font-semibold">{dialog ? t(`dialog.${dialog.kind}Title`) : t('dialog.moveTitle', { name: movingItem?.name })}</h3>
            <button type="button" onClick={closeModal} disabled={busy} aria-label={t('close')}><X className="h-4 w-4" /></button>
          </div>
          {dialog ? <>
            <label className="block text-xs text-gray-600">{t('dialog.name')}
              <input value={name} onChange={(event) => setName(event.target.value)} disabled={busy}
                className="mt-1 w-full rounded border border-gray-300 px-3 py-2 text-sm" />
            </label>
            <p className="mt-1 text-[11px] text-gray-400">{t('dialog.nameHint')}</p>
            {dialog.kind === 'create' && <label className="mt-3 block text-xs text-gray-600">{t(canKeep ? 'dialog.firstPluginOptional' : 'dialog.firstPlugin', nouns)}
              <select value={dialog.key} onChange={(event) => setDialog({ kind: 'create', key: event.target.value })} disabled={busy}
                className="mt-1 w-full rounded border border-gray-300 px-3 py-2 text-sm">
                <option value="">{t(canKeep ? 'dialog.noPlugin' : 'dialog.choosePlugin', nouns)}</option>
                {editableItems.map((item) => <option key={item.key} value={item.key}>{groupItemLabel(item)}</option>)}
              </select>
            </label>}
          </> : <label className="block text-xs text-gray-600">{t('dialog.destination')}
            <select value={destination} onChange={(event) => setDestination(event.target.value)} disabled={busy}
              className="mt-1 w-full rounded border border-gray-300 px-3 py-2 text-sm">
              <option value="">{t('ungrouped')}</option>
              {ordered.map((group) => <option key={group} value={group}>{groupLabel(group, t)}</option>)}
            </select>
          </label>}
          {errorBlock('mt-3')}
          <div className="mt-5 flex items-center justify-end gap-2">
            {!dialog && movingItem && <button type="button" onClick={() => openCreate(movingItem.key)} disabled={busy} className="mr-auto text-xs text-gray-600">{t('create')}</button>}
            <button type="button" onClick={closeModal} disabled={busy} className="rounded border px-3 py-1.5 text-xs">{t('cancel')}</button>
            <button type="button" disabled={busy} onClick={dialog ? submit : () => { if (movingItem && !movingItem.readOnlyReason) void moveItem(movingItem.key, destination || null); }}
              className="rounded bg-slate-700 px-3 py-1.5 text-xs text-white disabled:opacity-50">{busy ? t('saving') : t('save')}</button>
          </div>
      </GroupDialog>}
    </aside>
  );
}
