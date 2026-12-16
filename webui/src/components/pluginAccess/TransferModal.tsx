import { useEffect, useState } from 'react';
import type { TFunction } from 'i18next';
import { pluginAccessAPI, type ColleagueAccount } from '@/api/pluginAccess';
import { useToast } from '@/components/common/Toast';
import { extractErrorMessage } from '@/utils/error';
import AccessModal from './AccessModal';
import { BTN, BTN_PRIMARY, FIELD_LABEL, INPUT } from './styles';

/** 转移所有权 (the v0.5 prototype's transfer modal): pick the colleague; it takes effect once they accept. */
export default function TransferModal({
  t,
  type,
  id,
  name,
  ownerId,
  onClose,
  onSent,
}: {
  t: TFunction;
  type: string;
  id: string;
  name: string;
  ownerId?: string | null;
  onClose: () => void;
  onSent: () => void;
}) {
  const toast = useToast();
  const [users, setUsers] = useState<ColleagueAccount[] | null>(null);
  const [to, setTo] = useState('');
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;
    pluginAccessAPI.users()
      .then((res) => {
        if (cancelled) return;
        const others = res.data.filter((user) => user.active && user.id !== ownerId);
        setUsers(others);
        setTo((current) => current || others[0]?.id || '');
      })
      .catch(() => { if (!cancelled) setUsers([]); });
    return () => { cancelled = true; };
  }, [ownerId]);

  const submit = async () => {
    const receiver = users?.find((user) => user.id === to);
    if (!receiver) return;
    setSaving(true);
    try {
      await pluginAccessAPI.transfer(type, id, receiver.id);
      toast.success(t('transferModal.sent', { name: receiver.name }));
      onSent();
    } catch (error) {
      toast.error(t('requests.failed'), extractErrorMessage(error, ''));
      setSaving(false);
    }
  };

  return (
    <AccessModal
      title={t('transferModal.title', { name })}
      subtitle={t('transferModal.subtitle')}
      closeLabel={t('dialog.close')}
      onClose={onClose}
      testId="transfer-modal"
      footer={(
        <>
          <button type="button" className={BTN} onClick={onClose}>{t('dialog.cancel')}</button>
          <button type="button" className={BTN_PRIMARY} disabled={!to || saving} onClick={() => void submit()}>
            {t('transferModal.confirm')}
          </button>
        </>
      )}
    >
      <label className={FIELD_LABEL} htmlFor="transfer-to">{t('transferModal.to')}</label>
      {users && users.length === 0 ? (
        <p className="m-0 text-[13px] text-slate-500">{t('transferModal.noOne')}</p>
      ) : (
        <select id="transfer-to" className={`${INPUT} w-full`} value={to} onChange={(event) => setTo(event.target.value)} disabled={!users}>
          {(users ?? []).map((user) => (
            <option key={user.id} value={user.id}>{user.name}</option>
          ))}
        </select>
      )}
    </AccessModal>
  );
}
