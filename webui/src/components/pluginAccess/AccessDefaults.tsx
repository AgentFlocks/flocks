import { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { Loader2 } from 'lucide-react';
import { useToast } from '@/components/common/Toast';
import { pluginAccessAPI, type AccessSettings } from '@/api/pluginAccess';
import { notifyPluginAccessChanged } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import { RADIO_INPUT, checkChip, radioCard } from './styles';

/** The prototype's .settings-card. */
export const SETTINGS_CARD = 'rounded-xl border border-gray-200 bg-white px-5 py-[18px]';

/**
 * 安全配置's plugin cards (the v0.5 prototype's renderSecurityPage): what a
 * plugin installed from the hub starts as (默认协同 / 严格白名单), and whether
 * members find the official plugins not open to them. Each change saves at once.
 */
export default function AccessDefaults() {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  if (!ready) return <div className="flex h-32 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>;
  return <SettingsCards t={t} />;
}

function SettingsCards({ t }: { t: TFunction }) {
  const toast = useToast();
  const [settings, setSettings] = useState<AccessSettings | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    pluginAccessAPI.settings()
      .then((res) => setSettings(res.data))
      .catch((err) => setError(extractErrorMessage(err)));
  }, []);

  if (!settings) {
    return error
      ? <p className="text-sm text-red-600" role="alert">{error}</p>
      : <div className="flex h-32 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-gray-400" /></div>;
  }

  const save = async (next: AccessSettings, done: string) => {
    const before = settings;
    setSettings(next);
    setSaving(true);
    try {
      setSettings((await pluginAccessAPI.saveSettings(next)).data);
      toast.success(done);
      notifyPluginAccessChanged();
    } catch (err) {
      setSettings(before);
      toast.error(t('security.failed'), extractErrorMessage(err));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-3.5" data-testid="access-settings">
      <section className={SETTINGS_CARD}>
        <h3 className="mb-1 text-[15px] font-medium text-slate-900">{t('security.installTitle')}</h3>
        <p className="mb-3.5 text-[13px] text-slate-500">{t('security.installSub')}</p>
        <div className="flex flex-col gap-2" role="radiogroup" aria-label={t('security.installTitle')}>
          {(['all', 'none'] as const).map((option) => {
            const picked = settings.new_plugin_default === option;
            return (
              <label key={option} className={radioCard(picked, saving)}>
                <input
                  type="radio"
                  name="new-plugin-default"
                  className={RADIO_INPUT}
                  checked={picked}
                  disabled={saving}
                  onChange={() => void save({ ...settings, new_plugin_default: option }, t('security.installSaved'))}
                />
                <span>
                  <span className="block font-medium">{t(`security.install.${option}`)}</span>
                  <span className="mt-0.5 block text-[12.5px] text-slate-500">{t(`security.install.${option}Hint`)}</span>
                </span>
              </label>
            );
          })}
        </div>
      </section>
      <section className={SETTINGS_CARD}>
        <h3 className="mb-1 text-[15px] font-medium text-slate-900">{t('security.discoverTitle')}</h3>
        <p className="mb-3.5 text-[13px] text-slate-500">{t('security.discoverSub')}</p>
        <label className={`${checkChip(settings.members_can_discover)} max-w-[460px]`}>
          <input
            type="checkbox"
            className="shrink-0 accent-red-600"
            checked={settings.members_can_discover}
            disabled={saving}
            onChange={() => void save(
              { ...settings, members_can_discover: !settings.members_can_discover },
              settings.members_can_discover ? t('security.discoverOff') : t('security.discoverOn'),
            )}
          />
          <span>{t('security.discoverLabel')}</span>
        </label>
      </section>
    </div>
  );
}
