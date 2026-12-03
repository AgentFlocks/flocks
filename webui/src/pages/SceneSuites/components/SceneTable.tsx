import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import { canOpenDetail, displayDescription, displayName, isComingSoon, type RunningOperation } from '../model';
import { SceneIcon } from '../sceneIcons';
import {
  SceneItemActions,
  SceneSwitch,
  SceneVersion,
  SourceBadge,
  StatusBadges,
  type SceneItemHandlers,
} from './SceneCard';

/**
 * The list view, laid out like the skills table: name and description in one
 * column, the version, the switch and the actions aligned.
 */
export default function SceneTable({ suites, running, busyId, zh, handlers, openInTabHref }: {
  suites: HubSceneSuite[];
  running: (suiteId: string) => RunningOperation | null;
  busyId: string | null;
  zh: boolean;
  handlers: SceneItemHandlers;
  /** Where a scene opens in a browser tab of its own; none while it cannot open. */
  openInTabHref: (suite: HubSceneSuite) => string | undefined;
}) {
  const { t } = useTranslation('sceneSuites');
  return (
    <div className="overflow-x-auto rounded-xl border border-gray-200 bg-white">
      {/* Keep the table roles when narrow rows use grid instead of the browser's table layout. */}
      <table role="table" className="block w-full text-left text-sm lg:table">
        <thead role="rowgroup" className="block border-b border-gray-200 bg-gray-50 text-xs text-gray-500 lg:table-header-group">
          <tr role="row" className="grid grid-cols-2 lg:table-row">
            <th role="columnheader" scope="col" className="w-20 px-4 py-2.5 font-medium max-lg:sr-only">{t('table.type')}</th>
            <th role="columnheader" scope="col" className="px-3 py-2.5 font-medium lg:px-4">{t('table.name')}</th>
            <th role="columnheader" scope="col" className="w-40 px-4 py-2.5 font-medium max-lg:sr-only">{t('table.version')}</th>
            {/* Room for the switch and its 启用 / 停用 on one line. */}
            <th role="columnheader" scope="col" className="w-28 px-4 py-2.5 font-medium max-lg:sr-only">{t('table.enabled')}</th>
            <th role="columnheader" scope="col" className="bg-gray-50 px-3 py-2.5 text-right font-medium lg:sticky lg:right-0 lg:w-48 lg:px-4">{t('table.actions')}</th>
          </tr>
        </thead>
        <tbody role="rowgroup" className="block divide-y divide-gray-100 lg:table-row-group">
          {suites.map((suite) => {
            const operation = running(suite.id);
            const opens = canOpenDetail(suite);
            const soon = isComingSoon(suite);
            const name = displayName(suite, zh);
            return (
              <tr
                key={suite.id}
                role="row"
                data-suite-id={suite.id}
                onClick={() => { if (opens) handlers.onOpen(suite); }}
                className={`group grid grid-cols-[auto_minmax(0,1fr)] items-center gap-x-2 gap-y-2 px-3 py-3 lg:table-row lg:p-0 ${opens ? 'cursor-pointer hover:bg-gray-50' : ''}`}
              >
                <td role="cell" className="col-start-1 row-start-1 align-middle lg:px-4 lg:py-3"><SourceBadge suite={suite} /></td>
                {/* Takes what the other columns leave (max-w-0), its description cut short: a long
                    description would otherwise widen the table past its box and push the actions out of sight. */}
                <td role="cell" className="col-span-2 row-start-2 min-w-0 lg:max-w-0 lg:px-4 lg:py-3">
                  <div className="flex items-start gap-3">
                    <SceneIcon suite={suite} />
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="min-w-0 break-words font-semibold text-gray-900">{name}</span>
                        <StatusBadges suite={suite} running={operation} />
                      </div>
                      <p className="mt-1 max-w-xl truncate text-xs text-gray-500" title={displayDescription(suite, zh)}>
                        {displayDescription(suite, zh)}
                      </p>
                    </div>
                  </div>
                </td>
                <td role="cell" className="col-start-2 row-start-1 justify-self-end lg:px-4 lg:py-3">
                  <SceneVersion suite={suite} onVersion={() => handlers.onOpen(suite, 'versions')} />
                </td>
                <td role="cell" className="col-start-1 row-start-3 lg:px-4 lg:py-3" onClick={(event) => event.stopPropagation()}>
                  {soon || suite.locked ? <span className="text-gray-300">—</span> : (
                    <SceneSwitch suite={suite} running={operation} busy={busyId === suite.id} onToggle={handlers.onToggle} />
                  )}
                </td>
                {/* Hovered, the row's own colour, in the dark theme too (where the row takes the raised surface). */}
                <td role="cell" className={`col-start-2 row-start-3 bg-white lg:sticky lg:right-0 lg:px-4 lg:py-3 ${opens ? 'group-hover:bg-gray-50 dark:group-hover:bg-[var(--flocks-dark-surface-raised)]' : ''}`}>
                  {soon ? <span className="block text-right text-gray-300">—</span> : (
                    <div className="flex flex-wrap items-center justify-end gap-1 lg:flex-nowrap">
                      <SceneItemActions suite={suite} running={operation} handlers={handlers} openInTabHref={openInTabHref(suite)} name={name} />
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
