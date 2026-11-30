import { FolderInput, Pencil } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import { canOpenDetail, cardIcons, displayDescription, displayName, isComingSoon, primaryAction, type RunningOperation } from '../model';
import { SceneIcon } from '../sceneIcons';
import {
  CompositionAndVersion,
  IconAction,
  OpenInTabAction,
  PrimaryButton,
  SceneSwitch,
  SourceBadge,
  StatusBadges,
  type SceneItemHandlers,
} from './SceneCard';

/**
 * The list view, laid out like the skills table: name and description in one
 * column, parts and version, the switch and the actions aligned. Uninstall is
 * a card action only.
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
      <table className="w-full min-w-[860px] text-left text-sm">
        <thead className="border-b border-gray-200 bg-gray-50 text-xs text-gray-500">
          <tr>
            <th className="w-20 px-4 py-2.5 font-medium">{t('table.type')}</th>
            <th className="px-4 py-2.5 font-medium">{t('table.name')}</th>
            <th className="w-56 px-4 py-2.5 font-medium">{t('table.composition')}</th>
            <th className="w-24 px-4 py-2.5 font-medium">{t('table.enabled')}</th>
            <th className="w-48 px-4 py-2.5 text-right font-medium">{t('table.actions')}</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-gray-100">
          {suites.map((suite) => {
            const operation = running(suite.id);
            const opens = canOpenDetail(suite);
            const icons = cardIcons(suite, operation);
            const soon = isComingSoon(suite);
            const tabHref = openInTabHref(suite);
            return (
              <tr
                key={suite.id}
                data-suite-id={suite.id}
                onClick={() => { if (opens) handlers.onOpen(suite); }}
                className={opens ? 'cursor-pointer hover:bg-gray-50' : ''}
              >
                <td className="px-4 py-3 align-middle"><SourceBadge suite={suite} /></td>
                <td className="px-4 py-3">
                  <div className="flex items-start gap-3">
                    <SceneIcon suite={suite} />
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-gray-900">{displayName(suite, zh)}</span>
                        <StatusBadges suite={suite} running={operation} />
                      </div>
                      <p className="mt-1 max-w-xl truncate text-xs text-gray-500" title={displayDescription(suite, zh)}>
                        {displayDescription(suite, zh)}
                      </p>
                    </div>
                  </div>
                </td>
                <td className="px-4 py-3">
                  <CompositionAndVersion suite={suite} onVersion={() => handlers.onOpen(suite, 'versions')} />
                </td>
                <td className="px-4 py-3" onClick={(event) => event.stopPropagation()}>
                  {soon || suite.locked ? <span className="text-gray-300">—</span> : (
                    <SceneSwitch suite={suite} running={operation} busy={busyId === suite.id} onToggle={handlers.onToggle} />
                  )}
                </td>
                <td className="px-4 py-3">
                  {soon ? <span className="block text-right text-gray-300">—</span> : (
                    <div className="flex items-center justify-end gap-1">
                      {icons.group && (
                        <IconAction label={t('actions.group')} onClick={() => handlers.onGroup(suite)}>
                          <FolderInput className="h-4 w-4" aria-hidden="true" />
                        </IconAction>
                      )}
                      {icons.edit && (
                        <IconAction label={t('actions.editConfig')} disabled={!suite.canMaintain} onClick={() => handlers.onOpen(suite, 'workbench')}>
                          <Pencil className="h-4 w-4" aria-hidden="true" />
                        </IconAction>
                      )}
                      <PrimaryButton suite={suite} action={primaryAction(suite, operation)} onPrimary={handlers.onPrimary} />
                      {tabHref && <OpenInTabAction href={tabHref} name={displayName(suite, zh)} />}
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
