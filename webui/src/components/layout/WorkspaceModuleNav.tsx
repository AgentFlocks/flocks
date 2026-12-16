import { useEffect, useId, useRef, useState, type HTMLAttributes } from 'react';
import { useTranslation } from 'react-i18next';
import { Layers, type LucideIcon } from 'lucide-react';
import { SCENE_MANAGEMENT, type NavWorkspaceId } from '@/utils/navPartitions';
import { applyOrderByKey, navItemOrderStorageKey, readNavItemOrder, saveNavItemOrder } from '@/utils/workspaceNavOrder';

export interface HeaderWorkspace {
  id: NavWorkspaceId;
  name: string;
  icon: LucideIcon;
  separated?: boolean;
}

interface WorkspaceModuleNavProps {
  workspaces: HeaderWorkspace[];
  currentWorkspace: NavWorkspaceId | null;
  onSelectWorkspace: (id: NavWorkspaceId) => void;
  hasUnseenSuites: boolean;
}

const ORDER_SCOPE = 'header-modules';
const DRAG_TYPE = 'application/x-flocks-header-module';
// Pixels per line for a wheel that reports lines (Firefox with a mouse).
const WHEEL_LINE_PX = 40;

/** How far a vertical wheel turn moves the tabs sideways, in pixels. */
function wheelStep(event: WheelEvent, pageWidth: number) {
  if (event.deltaMode === 1) return event.deltaY * WHEEL_LINE_PX;
  if (event.deltaMode === 2) return event.deltaY * pageWidth;
  return event.deltaY;
}

export default function WorkspaceModuleNav({
  workspaces, currentWorkspace, onSelectWorkspace, hasUnseenSuites,
}: WorkspaceModuleNavProps) {
  const { t } = useTranslation('nav');
  const hintId = useId();
  const [order, setOrder] = useState(() => readNavItemOrder(ORDER_SCOPE));
  const [draggedId, setDraggedId] = useState<string | null>(null);
  const [dropTarget, setDropTarget] = useState<{ id: string; after: boolean } | null>(null);
  const [announcement, setAnnouncement] = useState('');
  const activeDrag = useRef<string | null>(null);
  const suppressClick = useRef(false);
  const navRef = useRef<HTMLElement>(null);
  const entries = applyOrderByKey<HeaderWorkspace>([
    ...workspaces,
    { id: SCENE_MANAGEMENT, name: t('sceneManagement'), icon: Layers, separated: true },
  ], (entry) => entry.id, order);

  useEffect(() => {
    const syncOrder = (event: StorageEvent) => {
      if (event.key === null || event.key === navItemOrderStorageKey(ORDER_SCOPE)) {
        setOrder(readNavItemOrder(ORDER_SCOPE));
      }
    };
    window.addEventListener('storage', syncOrder);
    return () => window.removeEventListener('storage', syncOrder);
  }, []);

  // A mouse wheel only turns up and down: when the tabs do not all fit, that moves
  // along them, so the ones past the edge can be reached without a trackpad.
  // Sideways scrolling (trackpad, Shift+wheel, which the browser turns sideways) and pinch zoom are left to it.
  useEffect(() => {
    const nav = navRef.current;
    if (!nav) return undefined;
    const scrollTabs = (event: WheelEvent) => {
      if (event.ctrlKey || event.shiftKey || Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return;
      const furthest = nav.scrollWidth - nav.clientWidth;
      if (furthest <= 0) return;
      const before = nav.scrollLeft;
      nav.scrollLeft = Math.min(furthest, Math.max(0, before + wheelStep(event, nav.clientWidth)));
      // At either end (zoomed, the end can sit a fraction short of furthest) the wheel is not taken.
      if (nav.scrollLeft !== before) event.preventDefault();
    };
    nav.addEventListener('wheel', scrollTabs, { passive: false });
    return () => nav.removeEventListener('wheel', scrollTabs);
  }, []);

  const resetDrag = () => {
    activeDrag.current = null;
    setDraggedId(null);
    setDropTarget(null);
  };

  const reorder = (sourceId: string, targetId: string, after: boolean) => {
    if (sourceId === targetId || !entries.some((entry) => entry.id === sourceId)) return;
    const remaining = entries.filter((entry) => entry.id !== sourceId);
    const targetIndex = remaining.findIndex((entry) => entry.id === targetId);
    const source = entries.find((entry) => entry.id === sourceId);
    if (targetIndex < 0 || !source) return;
    remaining.splice(targetIndex + (after ? 1 : 0), 0, source);
    if (remaining.every((entry, index) => entry.id === entries[index].id)) return;

    // Keep temporarily hidden suites in their saved slots, including while
    // navigation data is loading. Re-enabling a suite restores its position.
    const visibleIds = new Set(entries.map((entry) => entry.id));
    const savedIds = [...new Set([...order, ...entries.map((entry) => entry.id)])];
    let index = 0;
    const nextOrder = savedIds.map((id) => visibleIds.has(id) ? remaining[index++].id : id);
    setOrder(nextOrder);
    saveNavItemOrder(ORDER_SCOPE, nextOrder);
    setAnnouncement(t('moduleMoved', { name: source.name, position: remaining.findIndex((entry) => entry.id === sourceId) + 1, count: entries.length }));
  };

  const dragProps = (id: string): HTMLAttributes<HTMLElement> => ({
    draggable: true,
    title: t('reorderModulesHint'),
    'aria-describedby': hintId,
    'aria-keyshortcuts': 'Alt+ArrowLeft Alt+ArrowRight',
    onPointerDown: () => { suppressClick.current = false; },
    onClickCapture: (event) => {
      if (!suppressClick.current) return;
      event.preventDefault();
      event.stopPropagation();
      suppressClick.current = false;
    },
    onDragStart: (event) => {
      activeDrag.current = id;
      suppressClick.current = true;
      setDraggedId(id);
      event.dataTransfer.setData(DRAG_TYPE, id);
      event.dataTransfer.effectAllowed = 'move';
    },
    onDragOver: (event) => {
      if (!activeDrag.current || !entries.some((entry) => entry.id === activeDrag.current)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      const rect = event.currentTarget.getBoundingClientRect();
      setDropTarget({ id, after: event.clientX > rect.left + rect.width / 2 });
    },
    onDragLeave: (event) => {
      if (!event.currentTarget.contains(event.relatedTarget as Node | null)) setDropTarget(null);
    },
    onDrop: (event) => {
      const sourceId = activeDrag.current;
      if (!sourceId) return;
      event.preventDefault();
      if (event.dataTransfer.getData(DRAG_TYPE) === sourceId) {
        const rect = event.currentTarget.getBoundingClientRect();
        reorder(sourceId, id, event.clientX > rect.left + rect.width / 2);
      }
      resetDrag();
    },
    onDragEnd: resetDrag,
    onKeyDown: (event) => {
      suppressClick.current = false;
      if (event.key === 'Escape') resetDrag();
      if (!event.altKey || (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight')) return;
      event.preventDefault();
      const after = event.key === 'ArrowRight';
      const target = entries[entries.findIndex((entry) => entry.id === id) + (after ? 1 : -1)];
      if (target) reorder(id, target.id, after);
    },
  });

  return (
    // A thin scrollbar under the tabs shows there are more of them when they do not all fit.
    <nav ref={navRef} aria-label={t('modules')} className="module-tabs-scrollbar flex h-full min-w-0 items-stretch overflow-x-auto overflow-y-hidden">
      <span id={hintId} className="sr-only">{t('reorderModulesHint')}</span>
      <span role="status" className="sr-only">{announcement}</span>
      {/* As wide as the tabs even while the nav clips them: the header watches it to know when they crowd. */}
      <div data-module-tabs className="flex h-full shrink-0 items-stretch">
      {entries.map((entry, index) => {
        const isScenes = entry.id === SCENE_MANAGEMENT;
        const selected = entry.id === currentWorkspace;
        const Icon = entry.icon;
        const className = `relative flex shrink-0 cursor-grab select-none items-center gap-1 border-b-2 px-3 text-sm transition-colors active:cursor-grabbing focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ui-focus ${entry.separated && index > 0 ? 'ml-3 before:absolute before:-left-1.5 before:top-4 before:h-6 before:border-l before:border-ui-border' : ''} ${selected ? 'border-red-600 font-medium text-ui-text' : 'border-transparent font-normal text-ui-text hover:bg-ui-hover hover:text-ui-text'} ${draggedId === entry.id ? 'opacity-40' : ''}`;
        const content = <>
          <Icon className="hidden h-4 w-4 shrink-0 stroke-[1.75] xl:block" />
          <span className="whitespace-nowrap">{entry.name}</span>
          {isScenes && hasUnseenSuites && <>
            <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-red-500" aria-hidden="true" />
            <span className="sr-only">{t('newBadge')}</span>
          </>}
          {dropTarget?.id === entry.id && draggedId !== entry.id && <span aria-hidden="true" className={`pointer-events-none absolute inset-y-2 w-0.5 rounded bg-red-600 ${dropTarget.after ? 'right-0' : 'left-0'}`} />}
        </>;
        return (
          <button
            key={entry.id}
            {...dragProps(entry.id)}
            data-header-module={entry.id}
            aria-current={selected ? 'page' : undefined}
            className={className}
            type="button"
            onClick={() => onSelectWorkspace(entry.id)}
          >
            {content}
          </button>
        );
      })}
      </div>
    </nav>
  );
}
