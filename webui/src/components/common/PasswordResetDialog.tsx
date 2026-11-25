import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import PasswordInput from './PasswordInput';
import { extractErrorMessage } from '@/utils/error';

interface PasswordResetDialogProps {
  title: string;
  description: string;
  onCancel: () => void;
  onConfirm: (currentPassword: string) => Promise<void>;
}

/** Reauthenticate the operator for both self-service and administrator resets. */
export default function PasswordResetDialog({ title, description, onCancel, onConfirm }: PasswordResetDialogProps) {
  const { t } = useTranslation('auth');
  const [password, setPassword] = useState('');
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const dialogRef = useRef<HTMLDialogElement>(null);
  const pendingRef = useRef(false);

  useEffect(() => {
    const previous = document.activeElement;
    dialogRef.current?.showModal();
    return () => {
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus();
    };
  }, []);

  const cancel = () => {
    if (!pendingRef.current) onCancel();
  };
  const submit = async () => {
    if (!password || pendingRef.current) return;
    pendingRef.current = true;
    setPending(true);
    setError('');
    try {
      await onConfirm(password);
      setPassword('');
    } catch (err) {
      setError(extractErrorMessage(err, t('admin.resetFailedToast')));
    } finally {
      pendingRef.current = false;
      setPending(false);
    }
  };

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby="reset-password-title"
      aria-describedby="reset-password-description"
      className="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl bg-white p-6 shadow-xl backdrop:bg-black/40"
      onCancel={(event) => { event.preventDefault(); cancel(); }}
    >
      <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <h3 id="reset-password-title" className="text-lg font-semibold text-gray-900">{title}</h3>
        <p id="reset-password-description" className="mt-2 text-sm text-gray-500">{description}</p>
        <label htmlFor="reset-current-password" className="mt-5 mb-2 block text-sm text-gray-700">{t('fields.currentPassword')}</label>
        <PasswordInput
          id="reset-current-password"
          autoComplete="current-password"
          autoFocus
          required
          maxLength={128}
          value={password}
          disabled={pending}
          placeholder={t('fields.currentPasswordPlaceholder')}
          onChange={(event) => setPassword(event.target.value)}
        />
        {error && <p role="alert" className="mt-3 text-sm text-red-600">{error}</p>}
        <div className="mt-5 flex justify-end gap-3">
          <button type="button" disabled={pending} onClick={cancel} className="rounded-lg bg-gray-100 px-4 py-2 text-sm disabled:opacity-50">
            {t('common:button.cancel')}
          </button>
          <button type="submit" disabled={pending || !password} className="rounded-lg bg-slate-900 px-4 py-2 text-sm text-white disabled:opacity-50">
            {pending ? t('actions.submitting') : t('admin.resetConfirmButton')}
          </button>
        </div>
      </form>
    </dialog>
  );
}
