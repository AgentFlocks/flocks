import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import type { SceneGroups } from '@/api/sceneSuites';
import { displayName, isComingSoon } from '../model';
import SceneModal, { INPUT_CLASS, PRIMARY_BUTTON, SECONDARY_BUTTON } from './SceneModal';

export type GroupDialogState =
  | { mode: 'create'; firstSuiteId?: string | null }
  | { mode: 'rename'; groupId: string }
  | { mode: 'move'; suiteId: string };

/** Create, rename or move-into a group. Names are the user's own: only their groups are checked. */
export default function GroupDialog({ state, groups, suites, zh, busy, error, onClose, onCreate, onRename, onMove, onSwitchToCreate }: {
  state: GroupDialogState;
  groups: SceneGroups;
  suites: HubSceneSuite[];
  zh: boolean;
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onCreate: (name: string, firstSuiteId: string | null) => void;
  onRename: (groupId: string, name: string) => void;
  onMove: (suiteId: string, groupId: string | null) => void;
  onSwitchToCreate: (firstSuiteId: string) => void;
}) {
  const { t } = useTranslation('sceneSuites');
  const renaming = state.mode === 'rename' ? groups.groups.find((group) => group.id === state.groupId) : undefined;
  const [name, setName] = useState(renaming?.name ?? '');
  const [first, setFirst] = useState(state.mode === 'create' ? state.firstSuiteId ?? '' : '');
  const [destination, setDestination] = useState(state.mode === 'move' ? groups.members[state.suiteId] ?? '' : '');
  const moving = state.mode === 'move' ? suites.find((suite) => suite.id === state.suiteId) : undefined;
  const title = state.mode === 'create' ? t('groups.create') : state.mode === 'rename' ? t('groups.rename') : t('groups.move');
  const groupable = suites.filter((suite) => !isComingSoon(suite));

  const submit = () => {
    if (state.mode === 'create') onCreate(name, first || null);
    else if (state.mode === 'rename') onRename(state.groupId, name);
    else onMove(state.suiteId, destination || null);
  };

  return (
    <SceneModal
      title={title}
      onClose={onClose}
      footer={(
        <>
          {state.mode === 'move' && (
            <button type="button" className="mr-auto text-sm text-gray-600 hover:text-gray-900" onClick={() => onSwitchToCreate(state.suiteId)}>
              {t('groups.create')}
            </button>
          )}
          <button type="button" className={SECONDARY_BUTTON} onClick={onClose}>{t('groups.cancel')}</button>
          <button
            type="button"
            className={PRIMARY_BUTTON}
            disabled={busy || (state.mode !== 'move' && !name.trim())}
            onClick={submit}
          >
            {t('groups.save')}
          </button>
        </>
      )}
    >
      {state.mode === 'move' ? (
        <>
          <p className="font-medium text-gray-900">{moving ? displayName(moving, zh) : state.suiteId}</p>
          <label className="block space-y-1.5">
            <span className="text-gray-600">{t('groups.destination')}</span>
            <select className={INPUT_CLASS} value={destination} onChange={(event) => setDestination(event.target.value)}>
              <option value="">{t('groups.ungrouped')}</option>
              {groups.groups.map((group) => <option key={group.id} value={group.id}>{group.name}</option>)}
            </select>
          </label>
        </>
      ) : (
        <>
          <label className="block space-y-1.5">
            <span className="text-gray-600">{t('groups.name')}</span>
            <input
              className={INPUT_CLASS}
              maxLength={32}
              value={name}
              placeholder={t('groups.namePlaceholder')}
              autoFocus
              onChange={(event) => setName(event.target.value)}
              onKeyDown={(event) => { if (event.key === 'Enter' && name.trim()) submit(); }}
            />
          </label>
          {state.mode === 'create' && (
            <label className="block space-y-1.5">
              <span className="text-gray-600">{t('groups.firstScene')}</span>
              <select className={INPUT_CLASS} value={first} onChange={(event) => setFirst(event.target.value)}>
                <option value="">{t('groups.noFirstScene')}</option>
                {groupable.map((suite) => <option key={suite.id} value={suite.id}>{displayName(suite, zh)}</option>)}
              </select>
            </label>
          )}
        </>
      )}
      {error && <p role="alert" className="text-sm text-red-600">{error}</p>}
    </SceneModal>
  );
}
