import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { Check, Pin, Plus } from 'lucide-react';
import type { HubSceneSuite } from '@/api/hub';
import { useToast } from '@/components/common/Toast';
import { canPin, displayName, isPinned, opensInTab } from '@/pages/SceneSuites/model';
import { setScenePinned } from '@/pages/SceneSuites/pins';
import { SCENE_SUITES_PATH } from '@/utils/navPartitions';
import { sceneSuiteErrorMessage } from '@/utils/sceneSuites';
import HeaderMenu, { MENU_ITEM_CLASS, MENU_LABEL_CLASS, MENU_SEPARATOR_CLASS } from './HeaderMenu';

const TRIGGER_CLASS = 'flex h-8 shrink-0 items-center gap-1 rounded-lg px-2 text-sm text-ui-secondary transition-colors hover:bg-ui-hover hover:text-ui-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus [&_svg]:stroke-[1.75]';

/**
 * 「+ 添加场景」 at the end of the top tabs: which scenes have a tab of their own,
 * chosen right where the tabs are. The words go when the tabs need the room
 * (or on a phone); the tooltip and the accessible name stay.
 */
export default function ScenePinMenu({ suites }: { suites: HubSceneSuite[] }) {
  const { t, i18n } = useTranslation('nav');
  const toast = useToast();
  const [busyId, setBusyId] = useState<string | null>(null);
  const zh = i18n.language.toLowerCase().startsWith('zh');
  const candidates = suites.filter((suite) => canPin(suite) || isPinned(suite));
  if (candidates.length === 0) return null;
  const pinned = candidates.filter(isPinned).sort((left, right) => (left.pinOrder ?? 0) - (right.pinOrder ?? 0));
  const others = candidates.filter((suite) => !isPinned(suite));
  const label = t('pinScenes', { defaultValue: '添加场景' });

  const toggle = async (suite: HubSceneSuite) => {
    setBusyId(suite.id);
    try {
      await setScenePinned(suite.id, !isPinned(suite));
    } catch (err) {
      const failed = t('pinSceneFailed', { defaultValue: '置顶设置没有保存' });
      toast.error(failed, sceneSuiteErrorMessage(err, failed));
    } finally {
      setBusyId(null);
    }
  };

  // Why a scene cannot be pinned now: it has no tab to show yet.
  const reasonOf = (suite: HubSceneSuite): string | null => {
    if (isPinned(suite)) return null;
    if (suite.configured === false) return t('pinSceneNeedsConfig', { defaultValue: '待配置' });
    if (!opensInTab(suite)) return t('pinSceneOff', { defaultValue: '已停用' });
    return null;
  };

  return (
    <HeaderMenu
      label={label}
      title={t('pinScenesHint', { defaultValue: '选择放在顶部导航的场景' })}
      align="right"
      menuClassName="w-72"
      triggerClassName={TRIGGER_CLASS}
      trigger={(
        <>
          <Plus aria-hidden="true" className="h-4 w-4" />
          <span className="whitespace-nowrap max-md:hidden group-data-[crowded]/modules:hidden">{label}</span>
        </>
      )}
    >
      {(close) => (
        <>
          <div className={`${MENU_LABEL_CLASS} flex items-center justify-between gap-2`}>
            <span>{t('pinScenesTitle', { defaultValue: '放在顶部导航的场景' })}</span>
            <span className="tabular-nums">{t('pinScenesCount', { count: pinned.length, defaultValue: '已选 {{count}} 个' })}</span>
          </div>
          {[...pinned, ...others].map((suite) => {
            const checked = isPinned(suite);
            const reason = reasonOf(suite);
            return (
              <button
                key={suite.id}
                type="button"
                role="menuitemcheckbox"
                aria-checked={checked}
                disabled={busyId !== null || reason !== null}
                onClick={() => void toggle(suite)}
                className={`${MENU_ITEM_CLASS} disabled:cursor-not-allowed disabled:opacity-60`}
              >
                <Pin aria-hidden="true" className={`h-4 w-4 shrink-0 ${checked ? 'fill-current text-red-600' : 'text-ui-muted'}`} />
                <span className="min-w-0 flex-1 truncate">{displayName(suite, zh)}</span>
                {checked && <Check aria-hidden="true" className="h-4 w-4 shrink-0" />}
                {reason && <span className="shrink-0 text-xs text-ui-muted">{reason}</span>}
              </button>
            );
          })}
          <p className="px-2.5 pb-1 pt-1.5 text-xs text-ui-muted">
            {t('pinScenesOrderHint', { defaultValue: '拖动顶部的 tab 可以调整顺序' })}
          </p>
          <div className={MENU_SEPARATOR_CLASS} />
          <Link to={SCENE_SUITES_PATH} role="menuitem" onClick={() => close()} className={MENU_ITEM_CLASS}>
            {t('manageScenes', { defaultValue: '去场景管理' })}
          </Link>
        </>
      )}
    </HeaderMenu>
  );
}
