import { useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Loader2 } from 'lucide-react';
import { pluginAccessAPI } from '@/api/pluginAccess';
import { useToast } from '@/components/common/Toast';
import { notifyPluginAccessChanged } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';
import AccessModal from './AccessModal';
import { BTN, BTN_PRIMARY, FIELD_LABEL, INPUT } from './styles';

/** 申请使用 (the v0.5 prototype's requestUsage modal): a member asks the admins for a plugin they can only see. */
export default function RequestUseDialog({
  type,
  id,
  name,
  onClose,
  onSent,
}: {
  type: string;
  id: string;
  name: string;
  onClose: () => void;
  onSent?: () => void;
}) {
  const { t, ready } = useTranslation('pluginAccess', { useSuspense: false });
  const toast = useToast();
  const [note, setNote] = useState('');
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (!ready) return null;

  const send = async () => {
    setSending(true);
    setError(null);
    try {
      await pluginAccessAPI.requestUse(type, id, note);
      toast.success(t('request.sent'));
      notifyPluginAccessChanged();
      onSent?.();
      onClose();
    } catch (err) {
      setError(extractErrorMessage(err));
    } finally {
      setSending(false);
    }
  };

  return (
    <AccessModal
      title={t('request.title', { name })}
      subtitle={t('request.subtitle')}
      closeLabel={t('dialog.close')}
      onClose={onClose}
      testId="request-use-dialog"
      footer={(
        <>
          <button type="button" className={BTN} onClick={onClose}>{t('dialog.cancel')}</button>
          <button type="button" className={BTN_PRIMARY} disabled={sending} onClick={() => void send()}>
            {sending && <Loader2 className="h-3.5 w-3.5 animate-spin" />}
            {t('request.send')}
          </button>
        </>
      )}
    >
      <label className={FIELD_LABEL} htmlFor="request-use-reason">{t('request.reason')}</label>
      <textarea
        id="request-use-reason"
        className={`${INPUT} w-full resize-y`}
        rows={3}
        maxLength={500}
        value={note}
        placeholder={t('request.reasonPlaceholder')}
        onChange={(event) => setNote(event.target.value)}
      />
      {error && <p className="mt-2 text-[13px] text-red-600" role="alert">{error}</p>}
    </AccessModal>
  );
}
