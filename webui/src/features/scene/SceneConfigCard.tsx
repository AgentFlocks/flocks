import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { AlertTriangle, CheckCircle2, Eye, EyeOff, KeyRound, Loader2, ShieldCheck } from 'lucide-react';
import { sceneSuitesAPI, type SceneValidationResult } from '@/api/sceneSuites';
import { openSceneForUse } from '@/pages/SceneSuites/useScene';
import type { MessagePart } from '@/types';
import { sceneSuiteErrorMessage } from '@/utils/sceneSuites';

export const SCENE_CONFIG_TOOL = 'scene_config';

interface SceneMeta {
  action?: string;
  suiteId?: string;
  ok?: boolean;
  key?: string;
  label?: string;
  set?: boolean;
  validation?: SceneValidationResult | null;
  configured?: boolean;
}

function sceneMeta(part: MessagePart): SceneMeta | null {
  if (part.type !== 'tool' || part.tool !== SCENE_CONFIG_TOOL) return null;
  const meta = part.state?.metadata?.scene;
  return meta && typeof meta === 'object' ? (meta as SceneMeta) : null;
}

/** Calls drawn as cards: a secret request, and a check (alone or after a save). */
export function isSceneCardPart(part: MessagePart): boolean {
  if (part.state?.status !== 'completed') return false;
  const meta = sceneMeta(part);
  if (!meta?.suiteId) return false;
  if (meta.action === 'request_secret') return meta.ok === true;
  if (meta.action === 'validate') return true;
  return meta.action === 'save' && !!meta.validation;
}

function SecretCard({ meta }: { meta: SceneMeta }) {
  const { t } = useTranslation('session');
  const [value, setValue] = useState('');
  const [visible, setVisible] = useState(false);
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(meta.set === true);
  const [error, setError] = useState<string | null>(null);

  const submit = async () => {
    if (!meta.suiteId || !meta.key || !value.trim()) return;
    setBusy(true);
    setError(null);
    try {
      await sceneSuitesAPI.saveSecret(meta.suiteId, meta.key, value);
      setValue('');
      setSaved(true);
    } catch (err) {
      setError(sceneSuiteErrorMessage(err, t('sceneCard.secretFailed', { defaultValue: '保存失败' })));
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="my-2 rounded-xl border border-gray-200 bg-white p-4 text-sm" aria-label={meta.label}>
      <p className="flex items-center gap-2 font-semibold text-gray-900">
        <KeyRound className="h-4 w-4 text-gray-500" aria-hidden="true" />
        {meta.label}
      </p>
      <p className="mt-1 text-xs text-gray-500">
        {t('sceneCard.secretHint', { defaultValue: '凭据只保存在凭据库，不会出现在对话、摘要或日志里。' })}
      </p>
      <div className="mt-3 flex items-center gap-2">
        <input
          type={visible ? 'text' : 'password'}
          autoComplete="new-password"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => { if (event.key === 'Enter') void submit(); }}
          placeholder={saved ? t('sceneCard.secretReplace', { defaultValue: '已设置，可重新填写' }) : ''}
          aria-label={meta.label}
          className="min-w-0 flex-1 rounded-lg border border-gray-200 px-3 py-1.5 text-sm focus:border-red-400 focus:outline-none"
        />
        <button
          type="button"
          aria-label={visible ? t('sceneCard.hide', { defaultValue: '隐藏' }) : t('sceneCard.show', { defaultValue: '显示' })}
          onClick={() => setVisible((current) => !current)}
          className="rounded-lg border border-gray-200 p-2 text-gray-500 hover:bg-gray-50"
        >
          {visible ? <EyeOff className="h-4 w-4" aria-hidden="true" /> : <Eye className="h-4 w-4" aria-hidden="true" />}
        </button>
        <button
          type="button"
          disabled={busy || !value.trim()}
          onClick={() => void submit()}
          className="rounded-lg bg-gray-900 px-3 py-1.5 text-sm font-semibold text-white hover:bg-gray-800 disabled:opacity-50"
        >
          {busy ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : t('sceneCard.secretSubmit', { defaultValue: '安全提交' })}
        </button>
      </div>
      {saved && !error && (
        <p className="mt-2 flex items-center gap-1 text-xs text-green-700">
          <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
          {t('sceneCard.secretSaved', { defaultValue: '已安全保存' })}
        </p>
      )}
      {error && <p role="alert" className="mt-2 text-xs text-red-600">{error}</p>}
    </section>
  );
}

function CheckCard({ meta }: { meta: SceneMeta }) {
  const { t } = useTranslation('session');
  const navigate = useNavigate();
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const result = meta.validation;
  if (!result) return null;

  const use = async () => {
    if (!meta.suiteId) return;
    setOpening(true);
    setError(null);
    try {
      await openSceneForUse({ id: meta.suiteId }, navigate);
    } catch (err) {
      setError(sceneSuiteErrorMessage(err, t('sceneCard.useFailed', { defaultValue: '无法打开场景' })));
    } finally {
      setOpening(false);
    }
  };

  return (
    <section className={`my-2 rounded-xl border p-4 text-sm ${result.ok ? 'border-green-200 bg-green-50/40' : 'border-amber-200 bg-amber-50/40'}`}>
      <p className="flex items-center gap-2 font-semibold text-gray-900">
        {result.ok ? <ShieldCheck className="h-4 w-4 text-green-600" aria-hidden="true" /> : <AlertTriangle className="h-4 w-4 text-amber-600" aria-hidden="true" />}
        {result.ok ? t('sceneCard.checkPassed', { defaultValue: '配置验证通过' }) : t('sceneCard.checkFailed', { defaultValue: '配置验证未通过' })}
      </p>
      <ul className="mt-2 space-y-1 text-xs">
        {result.checks.map((check) => (
          <li key={check.id} className="flex items-start gap-1.5">
            {check.ok ? <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-green-600" aria-hidden="true" /> : <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber-600" aria-hidden="true" />}
            <span className="text-gray-800">{check.label}</span>
            {check.detail && <span className="text-gray-500">· {check.detail}</span>}
          </li>
        ))}
      </ul>
      {result.ok && (
        <div className="mt-3 flex items-center gap-2">
          <button
            type="button"
            disabled={opening}
            onClick={() => void use()}
            className="rounded-lg bg-gray-900 px-3 py-1.5 text-sm font-semibold text-white hover:bg-gray-800 disabled:opacity-50"
          >
            {opening ? <Loader2 className="h-4 w-4 animate-spin" aria-hidden="true" /> : t('sceneCard.useNow', { defaultValue: '立即使用' })}
          </button>
        </div>
      )}
      {error && <p role="alert" className="mt-2 text-xs text-red-600">{error}</p>}
    </section>
  );
}

/** The card of a ``scene_config`` call: the secure input of a secret, or the result of a check. */
export function SceneConfigToolPart({ part }: { part: MessagePart }) {
  const meta = sceneMeta(part);
  if (!meta) return null;
  if (meta.action === 'request_secret') return <SecretCard meta={meta} />;
  return <CheckCard meta={meta} />;
}
