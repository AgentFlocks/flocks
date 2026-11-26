import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { LayoutGrid, Loader2 } from 'lucide-react';
import type { HubSceneSuite } from '@/api/hub';
import { useToast } from '@/components/common/Toast';
import { useSceneSuiteUpdates } from '@/hooks/useSceneSuiteUpdates';
import { SCENE_SUITES_PATH } from '@/utils/navPartitions';
import { sceneSuiteErrorMessage } from '@/utils/sceneSuites';
import { displayName, socCategories } from './model';
import { SceneIcon } from './sceneIcons';
import { openSceneForUse } from './useScene';

/**
 * SOC 工作区: the installed scenes by business category, the same as the
 * workbench's SOC menu. A scene still to configure opens its configuration.
 */
export default function SocWorkspacePage() {
  const { t, i18n } = useTranslation('sceneSuites');
  const zh = i18n.language.toLowerCase().startsWith('zh');
  const navigate = useNavigate();
  const toast = useToast();
  const { suites, loading } = useSceneSuiteUpdates();
  const [opening, setOpening] = useState<string | null>(null);
  const categories = socCategories(suites, t('soc.uncategorized'));

  const open = async (suite: HubSceneSuite) => {
    if (suite.configured === false) {
      navigate(`${SCENE_SUITES_PATH}?scene=${encodeURIComponent(suite.id)}&tab=${suite.canMaintain ? 'workbench' : 'detail'}&detail=overview`);
      if (!suite.canMaintain) toast.warning(t(suite.configState === 'failed' ? 'soc.maintenanceCheckFailed' : 'soc.maintenanceOnly'));
      return;
    }
    setOpening(suite.id);
    try {
      await openSceneForUse(suite, navigate);
    } catch (err) {
      toast.error(t('toast.useFailed'), sceneSuiteErrorMessage(err, t('toast.useFailed')));
    } finally {
      setOpening(null);
    }
  };

  return (
    <div className="mx-auto w-full max-w-5xl">
      <div className="mb-5 flex items-center justify-between gap-3">
        <h1 className="flex items-center gap-2 text-xl font-bold text-gray-900">
          <LayoutGrid className="h-6 w-6 text-red-600" aria-hidden="true" />
          {t('soc.title')}
        </h1>
        <button type="button" onClick={() => navigate(SCENE_SUITES_PATH)} className="rounded-lg border border-gray-200 bg-white px-3 py-1.5 text-sm text-gray-700 hover:bg-gray-50">
          {t('soc.back')}
        </button>
      </div>
      {loading && suites.length === 0 ? (
        <Loader2 className="h-4 w-4 animate-spin text-gray-400" aria-hidden="true" />
      ) : categories.length === 0 ? (
        <p className="py-10 text-center text-sm text-gray-500">{t('soc.empty')}</p>
      ) : categories.map(({ name, suites: members }) => (
        <section key={name} className="mb-6">
          <h2 className="mb-2 text-sm font-semibold text-gray-700">{name}</h2>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {members.map((suite) => (
              <button
                key={suite.id}
                type="button"
                onClick={() => void open(suite)}
                disabled={opening === suite.id}
                className="flex items-center justify-between gap-3 rounded-xl border border-gray-200 bg-white px-4 py-3 text-left hover:shadow-sm disabled:opacity-60"
              >
                <span className="flex min-w-0 items-center gap-3">
                  <SceneIcon suite={suite} />
                  <span className="truncate text-sm font-semibold text-gray-900">{displayName(suite, zh)}</span>
                </span>
                <span className={`shrink-0 text-xs ${suite.configured === false ? 'text-amber-600' : 'text-gray-500'}`}>
                  {opening === suite.id ? <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                    : suite.configured === false ? t(suite.configState === 'failed' ? 'soc.checkFailed' : 'soc.needsConfig') : t('soc.enter')}
                </span>
              </button>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
