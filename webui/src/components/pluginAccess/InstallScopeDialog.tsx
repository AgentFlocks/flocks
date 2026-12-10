import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Download, Loader2 } from 'lucide-react';
import { pluginAccessAPI, type ShareTarget } from '@/api/pluginAccess';
import { usePluginAccessStatus } from '@/hooks/usePluginAccessStatus';
import AccessModal from './AccessModal';
import { BTN, BTN_PRIMARY, FIELD_LABEL, RADIO_INPUT, checkChip, radioCard } from './styles';

export interface InstallAccessChoice {
  /** 全员 / every ordinary member (the role) / the groups picked / nobody yet. */
  access: 'all' | 'role_member' | 'groups' | 'none';
  groups: string[];
}

const OPTIONS: InstallAccessChoice['access'][] = ['all', 'role_member', 'groups', 'none'];

/**
 * 安装插件并设置可用范围 (the v0.5 prototype's install modal): who may use the
 * plugin once it is in, chosen in the same step.  It opens on the default the
 * admins set; high-risk plugins and device connectors open on 暂不开放.
 */
export default function InstallScopeDialog({
  type,
  name,
  risk,
  onCancel,
  onConfirm,
}: {
  type: string;
  name: string;
  risk?: string;
  onCancel: () => void;
  onConfirm: (choice: InstallAccessChoice) => void;
}) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const status = usePluginAccessStatus();
  // Device connectors reach real systems: they start closed, as high-risk plugins do.
  const highRisk = risk === 'high' || type === 'device';
  const fallback = status?.settings?.new_plugin_default === 'none' ? 'none' : 'all';
  const [access, setAccess] = useState<InstallAccessChoice['access']>(highRisk ? 'none' : fallback);
  const [groups, setGroups] = useState<ShareTarget[] | null>(null);
  const [picked, setPicked] = useState<string[]>([]);

  useEffect(() => {
    pluginAccessAPI.shareTargets().then((res) => setGroups(res.data)).catch(() => setGroups([]));
  }, []);

  if (!ready) return null;

  const toggle = (id: string) => setPicked((current) => (current.includes(id) ? current.filter((item) => item !== id) : [...current, id]));

  return (
    <AccessModal
      title={t('install.title', { name })}
      subtitle={t('install.subtitle')}
      closeLabel={t('dialog.close')}
      onClose={onCancel}
      testId="install-scope-dialog"
      footer={(
        <>
          <button type="button" className={BTN} onClick={onCancel}>{t('dialog.cancel')}</button>
          <button
            type="button"
            className={BTN_PRIMARY}
            disabled={access === 'groups' && picked.length === 0}
            onClick={() => onConfirm({ access, groups: access === 'groups' ? picked : [] })}
          >
            <Download className="h-3.5 w-3.5" />
            {t('install.confirm')}
          </button>
        </>
      )}
    >
      <div className="flex flex-col gap-2" role="radiogroup">
        {OPTIONS.map((option) => (
          <label key={option} className={radioCard(access === option)}>
            <input type="radio" name="install-access" className={RADIO_INPUT} checked={access === option} onChange={() => setAccess(option)} />
            <div>
              <div className="font-medium">{t(`install.options.${option}.name`)}</div>
              <div className="text-xs text-slate-500">{t(`install.options.${option}.hint`)}</div>
            </div>
          </label>
        ))}
      </div>
      {access === 'groups' && (
        <div className="mt-3">
          <div className={FIELD_LABEL}>{t('install.pickGroups')}</div>
          {groups === null ? (
            <Loader2 className="h-4 w-4 animate-spin text-slate-400" />
          ) : groups.length === 0 ? (
            <p className="m-0 text-xs text-slate-500">{t('install.noGroups')}</p>
          ) : (
            <div className="grid grid-cols-[repeat(auto-fill,minmax(175px,1fr))] gap-2">
              {groups.map((group) => {
                const on = picked.includes(group.id);
                return (
                  <label key={group.id} className={checkChip(on)}>
                    <input type="checkbox" className="accent-red-600" checked={on} onChange={() => toggle(group.id)} />
                    <span className="min-w-0 truncate">{group.name}</span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}
    </AccessModal>
  );
}
