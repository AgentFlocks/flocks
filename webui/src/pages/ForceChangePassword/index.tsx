import { useCallback, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '@/contexts/AuthContext';
import { authApi, DEFAULT_PASSWORD_RULES, passwordShortfall, type PasswordRules } from '@/api/auth';
import PasswordInput from '@/components/common/PasswordInput';
import AuthLayout from '@/components/layout/AuthLayout';

// Keep the success notice on screen briefly before the auth refresh swaps this
// page out for the normal layout; otherwise the message is set on an already
// unmounted component and the user never sees it.
const SUCCESS_NOTICE_MS = 800;

export default function ForceChangePasswordPage() {
  const { t } = useTranslation('auth');
  const { user, refresh, logout } = useAuth();
  const [currentPassword, setCurrentPassword] = useState('');
  const [newPassword, setNewPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [success, setSuccess] = useState<string | null>(null);
  // What the new password must be (the account backend's policy), shown under
  // the field; asked again at each submit, so a policy changed meanwhile is the
  // one checked. Until the first answer, submitting waits.
  const [rules, setRules] = useState<PasswordRules>(DEFAULT_PASSWORD_RULES);
  const [rulesLoaded, setRulesLoaded] = useState(false);
  // Signing out: nothing more is sent from here until that ends (and should it
  // fail, the form comes back as it was).
  const [leaving, setLeaving] = useState(false);
  // The page's questions under way: withdrawn when it is left (signed out,
  // unmounted), after which nothing more is sent or shown.
  const asking = useRef<AbortController | null>(null);
  const sending = useRef<AbortController | null>(null);
  // The password was changed here: what is signed in must be read again, even
  // if a sign-out started meanwhile fails.
  const changed = useRef(false);

  /** The rules now: withdrawn (the page is being left, or a newer question took over) or unreadable are said apart. */
  const askRules = useCallback(async (): Promise<{ rules: PasswordRules } | 'withdrawn' | 'unreadable'> => {
    asking.current?.abort();
    const controller = new AbortController();
    asking.current = controller;
    try {
      const answer = await authApi.passwordRules({ signal: controller.signal });
      if (controller.signal.aborted) return 'withdrawn';
      setRules(answer);
      return { rules: answer };
    } catch {
      return controller.signal.aborted ? 'withdrawn' : 'unreadable';
    }
  }, []);

  const withdraw = useCallback(() => {
    asking.current?.abort();
    sending.current?.abort();
  }, []);

  /** Ask the rules for the form; only the question still standing opens it (StrictMode asks twice). */
  const loadRules = useCallback(() => {
    void askRules().then((answer) => {
      if (answer !== 'withdrawn') setRulesLoaded(true);
    });
  }, [askRules]);

  useEffect(() => {
    loadRules();
    return withdraw;
  }, [loadRules, withdraw]);

  const onLogout = async () => {
    if (leaving) return;
    setLeaving(true);
    // What this page still had under way is withdrawn first.
    withdraw();
    try {
      await logout();
    } catch {
      setLeaving(false);
      // The password is changed already: the session the change left is read
      // again (the reload the sign-out cut short), and the page moves on.
      if (changed.current) {
        await refresh();
        return;
      }
      // Still here: the form as it was, the rules asked again if they were cut off.
      setSubmitting(false);
      setError(t('forceChange.logoutFailed'));
      if (!rulesLoaded) loadRules();
    }
  };

  // Why the password must change: a one-time password, the policy's first
  // sign-in, or a password past the policy's period.
  const reason = user?.password_change_reason;
  const policyReason = reason === 'first_login' || reason === 'expired';
  const title = reason === 'first_login'
    ? t('forceChange.firstLoginTitle')
    : reason === 'expired' ? t('forceChange.expiredTitle') : t('forceChange.title');
  const items = (names: string[]) => names.map((name) => t(`forceChange.classes.${name}`)).join(t('forceChange.itemSeparator'));
  const wanted = (['lower', 'digit', 'upper', 'special'] as const).filter((name) => rules[`require_${name}`]);
  const rulesText = wanted.length
    ? t('forceChange.rulesInclude', { items: items([...wanted]), count: rules.min_length })
    : t('forceChange.rulesLength', { count: rules.min_length });

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!rulesLoaded || submitting || leaving) return;
    setSubmitting(true);
    setError(null);
    setSuccess(null);
    // The rules as they are now, in the server's words. Withdrawn (the page
    // is being left): nothing is sent. Unreadable: the length every new
    // password needs still holds here; the rest is the server's to check.
    const answer = await askRules();
    if (answer === 'withdrawn') return;
    const current = answer === 'unreadable' ? DEFAULT_PASSWORD_RULES : answer.rules;
    const { missing, short } = passwordShortfall(newPassword, current);
    if (short || missing.length) {
      setError(short && missing.length
        ? t('forceChange.tooShortAndMissing', { count: current.min_length, items: items(missing) })
        : short ? t('forceChange.tooShort', { count: current.min_length }) : t('forceChange.missing', { items: items(missing) }));
      setSubmitting(false);
      return;
    }
    if (newPassword !== confirmPassword) {
      setError(t('forceChange.passwordMismatch'));
      setSubmitting(false);
      return;
    }

    const controller = new AbortController();
    sending.current = controller;
    try {
      await authApi.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      }, { signal: controller.signal });
      if (controller.signal.aborted) return;
      changed.current = true;
      setCurrentPassword('');
      setNewPassword('');
      setConfirmPassword('');
      setSuccess(t('forceChange.success'));
      await new Promise((resolve) => setTimeout(resolve, SUCCESS_NOTICE_MS));
      // Left meanwhile (signed out): whoever is signed in by now is not this page's to refresh.
      if (controller.signal.aborted) return;
      await refresh();
    } catch (err: any) {
      if (controller.signal.aborted) return;
      setError(
        err?.response?.data?.message ||
          err?.response?.data?.detail ||
          err?.message ||
          t('forceChange.failed'),
      );
    } finally {
      // Withdrawn (the page is being left): stays locked until the sign-out ends.
      if (!controller.signal.aborted) setSubmitting(false);
    }
  };

  return (
    <AuthLayout>
      <form
        onSubmit={onSubmit}
        className="w-full max-w-lg bg-white border border-gray-200 rounded-xl p-6 shadow-sm space-y-4"
      >
        <div>
          <h1 className="text-xl font-semibold text-gray-900">{title}</h1>
          {policyReason ? (
            <p className="text-sm text-gray-500 mt-1">{t('forceChange.policyDescription')}</p>
          ) : (
            <p className="text-sm text-gray-500 mt-1">
              {t('forceChange.descriptionPrefix')}
              {' '}
              <span className="font-medium text-gray-700">{user?.username || '-'}</span>
              {' '}
              {t('forceChange.descriptionSuffix')}
            </p>
          )}
        </div>

        <div>
          <label className="text-sm text-gray-700 block mb-1">{t('fields.currentPassword')}</label>
          <PasswordInput
            value={currentPassword}
            onChange={(e) => setCurrentPassword(e.target.value)}
            placeholder={t('fields.currentPasswordPlaceholder')}
            autoComplete="current-password"
            required
          />
        </div>

        <div>
          <label className="text-sm text-gray-700 block mb-1">{t('fields.newPassword')}</label>
          <PasswordInput
            value={newPassword}
            onChange={(e) => setNewPassword(e.target.value)}
            placeholder={t('forceChange.newPasswordPlaceholder', { count: rules.min_length })}
            autoComplete="new-password"
            required
          />
        </div>

        <p id="force-change-rules" className="text-xs text-gray-500 -mt-2">{rulesText}</p>

        <div>
          <label className="text-sm text-gray-700 block mb-1">{t('fields.confirmNewPassword')}</label>
          <PasswordInput
            value={confirmPassword}
            onChange={(e) => setConfirmPassword(e.target.value)}
            placeholder={t('fields.confirmPasswordPlaceholder')}
            autoComplete="new-password"
            required
          />
        </div>

        {error && (
          <div className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2">
            {error}
          </div>
        )}
        {success && (
          <div className="text-sm text-green-700 bg-green-50 border border-green-200 rounded-lg px-3 py-2">
            {success}
          </div>
        )}

        <button
          type="submit"
          disabled={submitting || !rulesLoaded || leaving}
          className="w-full bg-slate-900 text-white rounded-lg py-2.5 font-medium hover:bg-slate-800 disabled:opacity-60"
        >
          {submitting ? t('forceChange.submitting') : t('forceChange.submitButton')}
        </button>

        <button
          type="button"
          disabled={leaving}
          onClick={() => void onLogout()}
          className="w-full text-sm text-gray-500 hover:text-gray-700"
        >
          {t('actions.logout')}
        </button>
      </form>
    </AuthLayout>
  );
}
