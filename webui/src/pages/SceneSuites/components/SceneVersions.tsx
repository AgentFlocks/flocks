import { useState } from 'react';
import { AlertTriangle, CheckCircle2, History, Layers, XCircle } from 'lucide-react';
import { useTranslation } from 'react-i18next';
import type { HubSceneSuite } from '@/api/hub';
import type { SceneDetail, SceneOperationRecord, SceneUpdateCheck } from '@/api/sceneSuites';
import { sceneSuiteErrorMessage } from '@/utils/sceneSuites';
import { isInstalled, isUpdatable } from '../model';
import { INPUT_CLASS, PRIMARY_BUTTON } from './SceneModal';

function beijingTime(at?: number | null): string | null {
  if (!at) return null;
  return new Date(at).toLocaleString('sv-SE', { timeZone: 'Asia/Shanghai', hour12: false }).replace('T', ' ');
}

const STATUS_TONE: Record<string, string> = {
  current: 'bg-green-50 text-green-700',
  available: 'bg-amber-50 text-amber-700',
  history: 'bg-gray-100 text-gray-500',
};

function RecordIcon({ status }: { status: SceneOperationRecord['status'] }) {
  if (status === 'success') return <CheckCircle2 className="h-4 w-4 text-green-600" aria-hidden="true" />;
  if (status === 'failed') return <AlertTriangle className="h-4 w-4 text-red-600" aria-hidden="true" />;
  if (status === 'cancelled') return <XCircle className="h-4 w-4 text-gray-400" aria-hidden="true" />;
  return <History className="h-4 w-4 text-sky-600" aria-hidden="true" />;
}

/**
 * 版本: where the scene comes from and where it is installed, one card for
 * its version (the installed one and whether a newer one is here, or the one
 * an install would bring), what each version changed (the newest available
 * one open), the update records of this workspace (the last three, older
 * ones on request), and what a newer version needs filled in before it can
 * be installed.
 */
export default function SceneVersions({ suite, detail, check, onSavePrepared }: {
  suite: HubSceneSuite;
  detail: SceneDetail;
  check: SceneUpdateCheck | null;
  /** Plain values and secrets the new version adds; secrets go to the secure store, never back to the page. */
  onSavePrepared: (values: Record<string, unknown>, secrets: Record<string, string>) => Promise<void>;
}) {
  const { t } = useTranslation('sceneSuites');
  const [showAll, setShowAll] = useState(false);
  const [prepared, setPrepared] = useState<Record<string, string>>({});
  const [preparedSecrets, setPreparedSecrets] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [prepareError, setPrepareError] = useState<string | null>(null);
  const installed = isInstalled(suite);
  const updatable = isUpdatable(suite);
  const installedVersion = detail.installedVersion ?? suite.installedVersion;
  const localVersion = detail.localVersion ?? suite.version;
  // The card is the one place the versions show: besides an update target, the
  // catalog's version whenever it is not the installed one (an install left
  // incomplete, a version never recorded), and then not called up to date.
  const otherLocalVersion = installed && !updatable && localVersion && localVersion !== installedVersion ? localVersion : null;
  const records = showAll ? detail.updateRecords : detail.updateRecords.slice(0, 3);
  const openVersion = detail.versions.find((entry) => entry.status === 'available')?.version
    ?? detail.versions[0]?.version;

  const savePrepared = async () => {
    setSaving(true);
    setPrepareError(null);
    try {
      const secrets = Object.fromEntries(Object.entries(preparedSecrets).filter(([, value]) => value.trim()));
      await onSavePrepared(prepared, secrets);
      setPreparedSecrets({});
    } catch (error) {
      setPrepareError(sceneSuiteErrorMessage(error, t('toast.actionFailed')));
    } finally {
      setSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      <dl className="grid grid-cols-[7rem_1fr] gap-x-4 gap-y-2 rounded-lg border border-gray-200 bg-gray-50 px-4 py-3 text-sm">
        <dt className="text-gray-500">{t('versions.source')}</dt>
        <dd className="text-gray-900">{detail.sourceLabel}</dd>
        {detail.installPath && (
          <>
            <dt className="text-gray-500">{t('versions.installPath')}</dt>
            <dd className="break-all font-mono text-xs text-gray-700">{detail.installPath}</dd>
          </>
        )}
      </dl>

      <div className="flex items-center justify-between rounded-lg border border-gray-200 px-4 py-3">
        {installed ? (
          <>
            <p className="text-sm">
              <span className="font-semibold text-gray-900">
                {t('versions.current')} {installedVersion ? `v${installedVersion}` : t('versions.notRecorded')}
              </span>
              {updatable && <span className="ml-2 text-xs text-gray-500">{t('versions.updatableTo', { version: `v${suite.version}` })}</span>}
              {otherLocalVersion && <span className="ml-2 text-xs text-gray-500">{t('versions.localVersion')} v{otherLocalVersion}</span>}
            </p>
            {!otherLocalVersion && (
              <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ${updatable ? 'bg-amber-50 text-amber-700' : 'bg-green-50 text-green-700'}`}>
                {updatable ? t('versions.newVersion') : t('versions.upToDate')}
              </span>
            )}
          </>
        ) : (
          // The header's badge already says it is not installed.
          <p className="text-sm font-semibold text-gray-900">{t('versions.installable')} v{localVersion}</p>
        )}
      </div>

      {updatable && check && !check.ok && (
        <section className="space-y-3 rounded-lg border border-amber-200 bg-amber-50/60 px-4 py-3 text-sm">
          {Object.keys(check.incompatible).length > 0 ? (
            <p className="flex items-start gap-2 text-red-700">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              <span>
                {t('versions.incompatible')}：
                {Object.entries(check.incompatible).map(([key, reason]) => `${key}（${reason}）`).join('；')}
              </span>
            </p>
          ) : (
            <>
              <h4 className="font-semibold text-gray-900">{t('versions.prepareTitle')}</h4>
              <p className="text-xs text-gray-600">{t('versions.prepareHint')}</p>
              {check.missing.filter((field) => field.type !== 'secret').map((field) => (
                <label key={field.key} className="block space-y-1">
                  <span className="text-xs text-gray-600">{field.label}{field.required ? ' *' : ''}</span>
                  {field.options?.length ? (
                    <select
                      className={INPUT_CLASS}
                      value={prepared[field.key] ?? ''}
                      onChange={(event) => setPrepared((current) => ({ ...current, [field.key]: event.target.value }))}
                    >
                      <option value="" />
                      {field.options.map((option) => (
                        <option key={String(option.value)} value={String(option.value)}>{option.label}</option>
                      ))}
                    </select>
                  ) : (
                    <input
                      className={INPUT_CLASS}
                      placeholder={field.placeholder ?? field.description}
                      value={prepared[field.key] ?? ''}
                      onChange={(event) => setPrepared((current) => ({ ...current, [field.key]: event.target.value }))}
                    />
                  )}
                </label>
              ))}
              {check.missing.filter((field) => field.type === 'secret').map((field) => (
                <label key={field.key} className="block space-y-1">
                  <span className="text-xs text-gray-600">{field.label}{field.required ? ' *' : ''}</span>
                  <input
                    type="password"
                    autoComplete="new-password"
                    className={INPUT_CLASS}
                    placeholder={t('versions.prepareSecretPlaceholder')}
                    value={preparedSecrets[field.key] ?? ''}
                    onChange={(event) => setPreparedSecrets((current) => ({ ...current, [field.key]: event.target.value }))}
                  />
                </label>
              ))}
              {prepareError && <p role="alert" className="text-xs text-red-600">{prepareError}</p>}
              <button type="button" className={PRIMARY_BUTTON} disabled={saving} onClick={() => void savePrepared()}>
                {t('versions.prepareSave')}
              </button>
            </>
          )}
        </section>
      )}

      <section>
        <h4 className="mb-2 flex items-center gap-2 text-sm font-semibold text-gray-900">
          <Layers className="h-4 w-4" aria-hidden="true" />
          {t('versions.changesTitle')}
        </h4>
        {detail.versions.length === 0 ? (
          <p className="text-sm text-gray-500">{detail.versionsNote}</p>
        ) : (
          <div className="space-y-2">
            {detail.versions.map((entry) => (
              <details key={entry.version} open={entry.version === openVersion} className="group rounded-lg border border-gray-200">
                <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2 px-3 py-2.5 text-sm">
                  <span className="font-semibold text-gray-900">v{entry.version}</span>
                  <span className={`rounded px-1.5 py-0.5 text-[11px] ${STATUS_TONE[entry.status]}`}>
                    {entry.status === 'current' ? t('versions.statusCurrent') : entry.status === 'available' ? t('versions.statusAvailable') : t('versions.statusHistory')}
                  </span>
                  <span className="min-w-0 flex-1 truncate text-gray-700" title={entry.title}>{entry.title}</span>
                  <span className="text-xs text-gray-500">{entry.date ?? t('versions.notRecorded')}</span>
                  <span className="text-xs text-gray-500">{t('versions.changeDetail')}</span>
                </summary>
                <div className="space-y-2 border-t border-gray-100 px-3 py-2.5 text-sm text-gray-700">
                  {entry.changes.length > 0 && (
                    <ul className="list-disc space-y-1 pl-5">
                      {entry.changes.map((change) => <li key={change}>{change}</li>)}
                    </ul>
                  )}
                  {entry.configImpact && (
                    <p className="text-xs"><span className="mr-3 text-gray-500">{t('versions.configImpact')}</span>{entry.configImpact}</p>
                  )}
                  {entry.dependencyImpact && (
                    <p className="text-xs"><span className="mr-3 text-gray-500">{t('versions.dependencyImpact')}</span>{entry.dependencyImpact}</p>
                  )}
                </div>
              </details>
            ))}
          </div>
        )}
      </section>

      <section>
        <h4 className="mb-2 flex items-center gap-2 text-sm font-semibold text-gray-900">
          <History className="h-4 w-4" aria-hidden="true" />
          {t('versions.recordsTitle')}
        </h4>
        {detail.updateRecords.length === 0 ? (
          <p className="text-sm text-gray-500">{t('versions.noRecords')}</p>
        ) : (
          <div className="divide-y divide-gray-100 rounded-lg border border-gray-200">
            {records.map((record) => (
              <details key={record.id} className="px-3 py-2.5 text-sm">
                <summary className="flex cursor-pointer list-none flex-wrap items-center gap-2">
                  <RecordIcon status={record.status} />
                  <span className="font-semibold text-gray-900">
                    {record.fromVersion ? `v${record.fromVersion}` : '—'} → {record.toVersion ? `v${record.toVersion}` : '—'}
                  </span>
                  <span className={`rounded px-1.5 py-0.5 text-[11px] ${record.status === 'success' ? 'bg-green-50 text-green-700' : record.status === 'failed' ? 'bg-amber-50 text-amber-700' : 'bg-gray-100 text-gray-500'}`}>
                    {t(`versions.status.${record.status}`)}
                  </span>
                  <span className="ml-auto text-xs text-gray-500">{beijingTime(record.startedAt) ?? t('versions.notRecorded')}</span>
                  <span className="text-xs text-gray-500">{t('versions.recordDetail')}</span>
                </summary>
                <div className="mt-2 flex flex-wrap items-start justify-between gap-2 text-xs text-gray-600">
                  <span>
                    {record.reason ? `${t('versions.reason')}：${record.reason}` : ''}
                    {record.status === 'success' && record.configPreserved ? `${t('versions.configPreserved')}：${t('versions.configPreservedYes')}` : ''}
                  </span>
                  <span className="text-gray-500">{t('versions.operator')}：{record.operatorName ?? t('versions.notRecorded')}</span>
                </div>
              </details>
            ))}
          </div>
        )}
        {!showAll && detail.updateRecords.length > 3 && (
          <button type="button" onClick={() => setShowAll(true)} className="mt-2 text-xs text-gray-600 hover:text-gray-900">
            {t('versions.older')}
          </button>
        )}
      </section>
    </div>
  );
}
