import { useRef, useState, type DragEvent } from 'react';
import { GripVertical, Pencil, Plus, Trash2 } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { SceneGroups } from '@/api/sceneSuites';
import type { GroupSelection } from '../model';

export const SCENE_DRAG_TYPE = 'application/x-flocks-scene';
const GROUP_DRAG_TYPE = 'application/x-flocks-scene-group';

/**
 * The user's own groups (per user: another user's groups never show here).
 * A scene card dropped on a group moves into it; groups reorder by dragging
 * their handle. A group with scenes in it cannot be deleted.
 */
export default function SceneGroupsPanel({ groups, counts, selection, onSelect, onCreate, onRename, onDelete, onMoveScene, onReorder }: {
  groups: SceneGroups;
  counts: { all: number; ungrouped: number; byGroup: Record<string, number> };
  selection: GroupSelection;
  onSelect: (selection: GroupSelection) => void;
  onCreate: () => void;
  onRename: (groupId: string) => void;
  onDelete: (groupId: string) => void;
  onMoveScene: (suiteId: string, groupId: string | null) => void;
  onReorder: (ids: string[]) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  const draggedGroup = useRef<string | null>(null);

  const acceptDrop = (event: DragEvent, target: string) => {
    const types = Array.from(event.dataTransfer.types);
    if (types.includes(SCENE_DRAG_TYPE) || (types.includes(GROUP_DRAG_TYPE) && target !== 'all' && target !== 'ungrouped')) {
      event.preventDefault();
      setDropTarget(target);
    }
  };

  const drop = (event: DragEvent, target: string) => {
    event.preventDefault();
    setDropTarget(null);
    const suiteId = event.dataTransfer.getData(SCENE_DRAG_TYPE);
    if (suiteId) {
      if (target === 'all') return;
      onMoveScene(suiteId, target === 'ungrouped' ? null : target);
      return;
    }
    const groupId = event.dataTransfer.getData(GROUP_DRAG_TYPE) || draggedGroup.current;
    if (groupId && target !== groupId && target !== 'all' && target !== 'ungrouped') {
      const ids = groups.groups.map((group) => group.id).filter((id) => id !== groupId);
      const at = ids.indexOf(target);
      ids.splice(at < 0 ? ids.length : at, 0, groupId);
      onReorder(ids);
    }
    draggedGroup.current = null;
  };

  const row = (id: GroupSelection, label: string, count: number, extra?: React.ReactNode, handle?: React.ReactNode) => (
    <div
      key={id}
      onDragOver={(event) => acceptDrop(event, id)}
      onDragLeave={() => setDropTarget((current) => (current === id ? null : current))}
      onDrop={(event) => drop(event, id)}
      className={`group flex items-center gap-1 rounded-lg px-2 ${selection === id ? 'bg-gray-100' : 'hover:bg-gray-50'} ${dropTarget === id ? 'ring-2 ring-red-300' : ''}`}
    >
      {handle}
      <button
        type="button"
        aria-current={selection === id ? 'true' : undefined}
        onClick={() => onSelect(id)}
        className={`min-w-0 flex-1 truncate py-2 text-left text-sm ${selection === id ? 'font-semibold text-gray-900' : 'text-gray-700'}`}
      >
        {label}
      </button>
      <span className="text-xs text-gray-400">{count}</span>
      {extra}
    </div>
  );

  return (
    <nav aria-label={t('groups.title')} className="w-full shrink-0 md:w-52">
      <div className="mb-2 flex items-center justify-between px-2">
        <span className="text-sm font-semibold text-gray-900">{t('groups.title')}</span>
        <button
          type="button"
          aria-label={t('groups.create')}
          title={t('groups.create')}
          onClick={onCreate}
          className="rounded-md p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-800"
        >
          <Plus className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
      <div className="space-y-0.5" title={t('groups.dropHint')}>
        {row('all', t('groups.all'), counts.all)}
        {groups.groups.map((group) => {
          const count = counts.byGroup[group.id] ?? 0;
          return row(
            group.id,
            group.name,
            count,
            <span className="flex items-center">
              <button
                type="button"
                aria-label={`${t('groups.rename')}：${group.name}`}
                title={t('groups.rename')}
                onClick={() => onRename(group.id)}
                className="rounded p-1 text-gray-400 hover:text-gray-700"
              >
                <Pencil className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
              <button
                type="button"
                aria-label={`${t('groups.delete')}：${group.name}`}
                title={count > 0 ? t('groups.deleteBlocked') : t('groups.delete')}
                disabled={count > 0}
                onClick={() => onDelete(group.id)}
                className="rounded p-1 text-gray-400 hover:text-red-600 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:text-gray-400"
              >
                <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
              </button>
            </span>,
            <span
              draggable
              title={t('groups.dragHint')}
              aria-hidden="true"
              onDragStart={(event) => {
                draggedGroup.current = group.id;
                event.dataTransfer.setData(GROUP_DRAG_TYPE, group.id);
                event.dataTransfer.effectAllowed = 'move';
              }}
              className="cursor-grab text-gray-300 hover:text-gray-500"
            >
              <GripVertical className="h-3.5 w-3.5" />
            </span>,
          );
        })}
        {row('ungrouped', t('groups.ungrouped'), counts.ungrouped)}
      </div>
    </nav>
  );
}
