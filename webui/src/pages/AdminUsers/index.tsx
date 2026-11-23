import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { authApi } from '@/api/auth';
import CopyButton from '@/components/common/CopyButton';
import { useAuth } from '@/contexts/AuthContext';
import { useToast } from '@/components/common/Toast';
import PasswordInput from '@/components/common/PasswordInput';
import { extractErrorMessage } from '@/utils/error';

function formatDateTime(value: string | null | undefined, locale: string) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(locale, { hour12: false });
}

function roleLabel(role: string, t: (key: string) => string) {
  return role === 'admin' ? t('admin.roleAdmin') : t('admin.roleMember');
}

/** Current local account: who is signed in, and a one-time password reset for it. */
export default function AdminUsersPage() {
  const { t, i18n } = useTranslation('auth');
  const { user, logout } = useAuth();
  const toast = useToast();
  const [resetOpen, setResetOpen] = useState(false);
  const [currentPassword, setCurrentPassword] = useState('');
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState('');
  const resetDialogRef = useRef<HTMLDialogElement>(null);
  const resettingRef = useRef(false);

  useEffect(() => {
    if (resetOpen) resetDialogRef.current?.showModal();
  }, [resetOpen]);

  const closeResetDialog = () => {
    if (resettingRef.current) return;
    setResetOpen(false);
    setCurrentPassword('');
    setResetError('');
  };
  const [credentialModal, setCredentialModal] = useState<{
    username: string;
    password: string;
    description: string;
    doneText: string;
    warning: string;
    logoutAfterClose: boolean;
  } | null>(null);

  const closeCredentialModal = () => {
    const shouldLogout = credentialModal?.logoutAfterClose;
    setCredentialModal(null);
    if (shouldLogout) {
      void logout();
    }
  };

  const resetOwnPassword = async () => {
    if (!currentPassword || resettingRef.current) return;
    resettingRef.current = true;
    setResetting(true);
    setResetError('');
    try {
      const result = await authApi.resetPassword(currentPassword);
      setCurrentPassword('');
      setResetOpen(false);
      if (result.temporary_password && user) {
        setCredentialModal({
          username: user.username,
          password: result.temporary_password,
          description: t('admin.resetDialogDescription'),
          doneText: t('admin.resetDialogDone'),
          warning: t('admin.resetDialogWarning'),
          logoutAfterClose: true,
        });
      } else {
        toast.success(t('admin.resetSuccessToast'));
        await logout();
      }
    } catch (err: any) {
      setResetError(extractErrorMessage(err, t('admin.resetFailedToast')));
    } finally {
      resettingRef.current = false;
      setResetting(false);
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h2 className="text-base font-semibold text-gray-900">{t('admin.listTitle')}</h2>
          <p className="mt-1 text-sm text-gray-500">{t('admin.sectionDescription')}</p>
        </div>
      </div>

      <div className="bg-white border border-gray-200 rounded-xl overflow-hidden max-md:overflow-x-auto">
        <table className="w-full text-sm max-md:min-w-[36rem]">
          <thead className="bg-gray-50 text-gray-600">
            <tr>
              <th className="text-left px-4 py-3">{t('admin.columnUsername')}</th>
              <th className="text-left px-4 py-3">{t('admin.columnRole')}</th>
              <th className="text-left px-4 py-3">{t('admin.columnLastLogin')}</th>
              <th className="text-left px-4 py-3">{t('admin.columnActions')}</th>
            </tr>
          </thead>
          <tbody>
            {user && (
              <tr className="border-t border-gray-100 align-top">
                <td className="px-4 py-3">
                  <div className="font-medium text-gray-900">{user.username}</div>
                  <div className="mt-1 text-xs text-blue-600">{t('admin.currentAccountTag')}</div>
                </td>
                <td className="px-4 py-3">{roleLabel(user.role, t)}</td>
                <td className="px-4 py-3 whitespace-nowrap">
                  {formatDateTime(user.last_login_at, i18n.language)}
                </td>
                <td className="px-4 py-3">
                  <button
                    type="button"
                    onClick={() => setResetOpen(true)}
                    className="text-blue-600 hover:underline"
                  >
                    {t('admin.resetAction')}
                  </button>
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {resetOpen && (
        <dialog
          ref={resetDialogRef}
          aria-labelledby="reset-password-title"
          aria-describedby="reset-password-description"
          className="m-auto w-[calc(100%-2rem)] max-w-md rounded-2xl bg-white p-6 shadow-xl backdrop:bg-black/40"
          onCancel={(event) => { event.preventDefault(); closeResetDialog(); }}
        >
          <form onSubmit={(event) => { event.preventDefault(); void resetOwnPassword(); }}>
            <h3 id="reset-password-title" className="text-lg font-semibold text-gray-900">{t('admin.resetConfirmTitle')}</h3>
            <p id="reset-password-description" className="mt-2 text-sm text-gray-500">{t('admin.resetConfirmDescription')}</p>
            <label htmlFor="reset-current-password" className="mt-5 mb-2 block text-sm text-gray-700">{t('fields.currentPassword')}</label>
            <PasswordInput
              id="reset-current-password"
              autoComplete="current-password"
              autoFocus
              required
              maxLength={128}
              value={currentPassword}
              disabled={resetting}
              placeholder={t('fields.currentPasswordPlaceholder')}
              onChange={(event) => setCurrentPassword(event.target.value)}
            />
            {resetError && <p role="alert" className="mt-3 text-sm text-red-600">{resetError}</p>}
            <div className="mt-5 flex justify-end gap-3">
              <button type="button" disabled={resetting} onClick={closeResetDialog} className="rounded-lg bg-gray-100 px-4 py-2 text-sm disabled:opacity-50">{t('common:button.cancel')}</button>
              <button type="submit" disabled={resetting || !currentPassword} className="rounded-lg bg-slate-900 px-4 py-2 text-sm text-white disabled:opacity-50">
                {resetting ? t('actions.submitting') : t('admin.resetConfirmButton')}
              </button>
            </div>
          </form>
        </dialog>
      )}

      {credentialModal && (
        <>
          <div className="fixed inset-0 bg-black/40 z-40" onClick={closeCredentialModal} />
          <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
            <div className="w-full max-w-md rounded-2xl bg-white p-6 shadow-xl">
              <div className="flex items-start justify-between gap-4">
                <div>
                  <h3 className="text-lg font-semibold text-gray-900">{t('admin.resetDialogTitle')}</h3>
                  <p className="mt-1 text-sm text-gray-500">{credentialModal.description}</p>
                </div>
                <button
                  type="button"
                  onClick={closeCredentialModal}
                  className="text-sm text-gray-400 hover:text-gray-600"
                >
                  {t('admin.resetDialogClose')}
                </button>
              </div>
              <div className="mt-5 space-y-4">
                <div className="rounded-xl border border-amber-200 bg-amber-50 p-4">
                  <div className="rounded-lg border border-amber-200 bg-white px-3 py-3">
                    <div className="text-xs text-gray-500">{t('admin.resetDialogUsernameLabel')}</div>
                    <div className="mt-1 font-medium text-gray-900">{credentialModal.username}</div>
                  </div>
                  <div className="mt-3 rounded-lg border border-amber-200 bg-white px-3 py-3">
                    <div className="flex items-center justify-between gap-3">
                      <div>
                        <div className="text-xs text-gray-500">{t('admin.resetDialogPasswordLabel')}</div>
                        <div className="mt-1 font-mono text-base font-semibold text-gray-900">
                          {credentialModal.password}
                        </div>
                      </div>
                      <CopyButton text={credentialModal.password} />
                    </div>
                  </div>
                  <div className="mt-3 text-sm text-amber-900">{credentialModal.warning}</div>
                </div>
                <div className="flex justify-end">
                  <button
                    type="button"
                    onClick={closeCredentialModal}
                    className="rounded-lg bg-slate-900 px-4 py-2 text-sm font-medium text-white"
                  >
                    {credentialModal.doneText}
                  </button>
                </div>
              </div>
            </div>
          </div>
        </>
      )}
    </div>
  );
}
