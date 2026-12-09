import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Loader2 } from 'lucide-react';
import type { i18n as I18n } from 'i18next';
import { useTranslation } from 'react-i18next';
import registry, {
  type ExtensionFormLoginMethod,
  type ExtensionLoginMethod,
  type ExtensionRedirectLoginMethod,
} from '@ext/registry';
import { useAuth } from '@/contexts/AuthContext';
import type { LoginOptions } from '@/contexts/authState';
import { requestConfirm } from '@/components/common/ConfirmDialog';
import PasswordInput from '@/components/common/PasswordInput';
import AuthLayout from '@/components/layout/AuthLayout';
import { useProductName } from '@/contexts/ProductNameContext';
import { safeReturnTo } from '@/utils/sessionUrl';

// The local account's tab, kept apart from the extensions' ids (`ext:<id>`)
// so no extension can stand in for it.
const LOCAL = 'local';
/** How long the page waits for the extensions to say whether they are available. */
export const PROBE_TIMEOUT_MS = 3000;

const tabKey = (method: ExtensionLoginMethod) => `ext:${method.id}`;
const isRedirect = (method: ExtensionLoginMethod): method is ExtensionRedirectLoginMethod => method.kind === 'redirect';
const isForm = (method: ExtensionLoginMethod): method is ExtensionFormLoginMethod => method.kind !== 'redirect';

/** The address parameters another site's sign-in comes back to the login page with. */
const RETURN_PARAMS = ['login_method', 'login_error', 'login_pending', 'sessions_to_end'];

/**
 * How another site's sign-in ended, as the backend sent the browser back:
 * refused (`error`, a code) or stopped at the account's session limit
 * (`sessionsToEnd`); null when the page was not opened that way.
 */
interface RedirectReturn {
  methodId: string;
  error?: string;
  sessionsToEnd?: number;
}

function readRedirectReturn(search: string): RedirectReturn | null {
  const params = new URLSearchParams(search);
  const methodId = params.get('login_method');
  if (!methodId) return null;
  if (params.get('login_pending') === 'session_limit') {
    const count = Number(params.get('sessions_to_end'));
    return { methodId, sessionsToEnd: Number.isInteger(count) && count > 1 ? count : 1 };
  }
  const error = params.get('login_error');
  if (!error) return null;
  // Only a plain code names a message: anything else gets the general one.
  return { methodId, error: /^[a-z0-9_]{1,64}$/.test(error) ? error : '' };
}

/** What a refused sign-in says, or null when it says nothing usable. */
function failureText(err: any): string | null {
  const detail = err?.response?.data?.message ?? err?.response?.data?.detail;
  return (typeof detail === 'string' && detail)
    || (typeof detail?.message === 'string' && detail.message)
    || (typeof err?.message === 'string' && err.message)
    || null;
}

/**
 * How many of its oldest sessions the account would end, when a sign-in was
 * refused at its session limit; 0 when it was refused for anything else.
 */
function atSessionLimit(err: any): number {
  if (err?.response?.status !== 409) return 0;
  const data = err?.response?.data;
  const refusal = data?.message?.code === 'session_limit' ? data.message : data?.detail?.code === 'session_limit' ? data.detail : null;
  if (!refusal) return 0;
  const count = Number(refusal.sessions_to_end);
  return Number.isInteger(count) && count > 1 ? count : 1;
}

/** The registered methods, each id once (the first registration wins), then in their order. */
function registeredMethods(): ExtensionLoginMethod[] {
  const seen = new Set<string>();
  const methods: ExtensionLoginMethod[] = [];
  for (const method of registry.loginMethods ?? []) {
    if (!method?.id || seen.has(method.id)) {
      console.warn('[login] login method ignored: missing or repeated id', method?.id);
      continue;
    }
    if (isRedirect(method) ? typeof method.redirectUrl !== 'function' : typeof method.login !== 'function') {
      console.warn('[login] login method ignored: no way to sign in', method.id);
      continue;
    }
    seen.add(method.id);
    methods.push(method);
  }
  // A stable sort: equal orders keep the order they were registered in.
  return methods.sort((a, b) => (a.order ?? 0) - (b.order ?? 0));
}

/**
 * Whether a method's own namespace is loaded (true for none, or `auth`). A
 * loader that throws, rejects or hangs only drops its method: the local
 * account's form depends on `auth` alone.
 */
function loadNamespace(i18n: I18n | undefined, ns: string | undefined): Promise<boolean> {
  if (!ns || ns === 'auth') return Promise.resolve(true);
  if (!i18n?.loadNamespaces) return Promise.resolve(false);
  try {
    return Promise.resolve(i18n.loadNamespaces(ns)).then(
      () => (typeof i18n.hasLoadedNamespace === 'function' ? i18n.hasLoadedNamespace(ns) : true),
      () => false,
    );
  } catch {
    return Promise.resolve(false);
  }
}

function probeAvailable(method: ExtensionLoginMethod): Promise<boolean> {
  try {
    return Promise.resolve(method.available()).then((answer) => answer === true, () => false);
  } catch {
    return Promise.resolve(false);
  }
}

/**
 * The extension methods available now. Each is asked on its own, together
 * with loading its namespace (one that throws, rejects or hangs only drops
 * itself); the page waits for all of them, at most PROBE_TIMEOUT_MS, and then
 * draws once, so the form never moves under the person typing. An answer
 * after that is ignored; `missed` says one came too late, and `retry` asks
 * again (the form stays as it is until the answers are in).
 */
function useAvailableMethods(
  candidates: ExtensionLoginMethod[],
  i18n: I18n | undefined,
): { methods: ExtensionLoginMethod[]; settled: boolean; missed: boolean; checking: boolean; retry: () => void } {
  const [state, setState] = useState(() => ({
    methods: [] as ExtensionLoginMethod[],
    settled: candidates.length === 0,
    missed: false,
    checking: candidates.length > 0,
  }));
  const [round, setRound] = useState(0);
  const i18nRef = useRef(i18n);
  i18nRef.current = i18n;
  useEffect(() => {
    if (candidates.length === 0) return undefined;
    let done = false;
    const answers = new Map<string, boolean>();
    const finish = () => {
      if (done) return;
      done = true;
      setState({
        methods: candidates.filter((method) => answers.get(method.id) === true),
        settled: true,
        missed: answers.size < candidates.length,
        checking: false,
      });
    };
    setState((prev) => ({ ...prev, checking: true }));
    const timer = setTimeout(finish, PROBE_TIMEOUT_MS);
    for (const method of candidates) {
      void Promise.all([probeAvailable(method), loadNamespace(i18nRef.current, method.ns)])
        .then(([available, loaded]) => available && loaded)
        .then((answer) => {
          answers.set(method.id, answer);
          if (answers.size === candidates.length) {
            clearTimeout(timer);
            finish();
          }
        });
    }
    return () => {
      done = true;
      clearTimeout(timer);
    };
  }, [candidates, round]);
  const retry = useCallback(() => setRound((value) => value + 1), []);
  return { ...state, retry };
}

export default function LoginPage() {
  const candidates = useMemo(registeredMethods, []);
  // The page waits for `auth` alone; each extension's namespace loads with its
  // availability check, so one that cannot load drops only its own tab.
  const { t, i18n, ready } = useTranslation('auth', { useSuspense: false });
  const { login, loginWith } = useAuth();
  const { productName } = useProductName();
  const { methods, settled, missed, checking, retry } = useAvailableMethods(candidates, i18n);
  const forms = useMemo(() => methods.filter(isForm), [methods]);
  const redirects = useMemo(() => methods.filter(isRedirect), [methods]);
  const [methodKey, setMethodKey] = useState(LOCAL);
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Empty fields are answered under each field; the server only judges filled-in credentials.
  const [fieldErrors, setFieldErrors] = useState<{ username?: string; password?: string }>({});
  const tabRefs = useRef<Record<string, HTMLButtonElement | null>>({});
  // The other site's sign-in a button sent the browser to (its buttons wait meanwhile).
  const [leaving, setLeaving] = useState<string | null>(null);
  // How another site's sign-in ended, read once from the address it came back to.
  const [returned, setReturned] = useState(() => readRedirectReturn(window.location.search));

  const method = forms.find((item) => tabKey(item) === methodKey) ?? null;
  const tabs = forms.length > 0 ? [LOCAL, ...forms.map(tabKey)] : [];
  const label = (key: string, ns?: string) => t(key, { ns: ns ?? 'auth' });
  const nameOf = (item: ExtensionRedirectLoginMethod) => label(item.nameKey ?? item.labelKey, item.ns);

  // A method found again by a retry keeps the one in use if it is still there
  // (not while a sign-in is under way: its answer belongs to the method it was sent with).
  useEffect(() => {
    if (!submitting && methodKey !== LOCAL && !forms.some((item) => tabKey(item) === methodKey)) setMethodKey(LOCAL);
  }, [forms, methodKey, submitting]);

  // A late answer (a session limit asked about after the page went) does nothing,
  // and a question still open when the page goes is withdrawn.
  const mounted = useRef(true);
  const asking = useRef<AbortController | null>(null);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      asking.current?.abort();
    };
  }, []);

  // The address is cleaned at once: a reload neither says it again nor asks again.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    if (!RETURN_PARAMS.some((key) => params.has(key))) return;
    for (const key of RETURN_PARAMS) params.delete(key);
    const search = params.toString();
    window.history.replaceState(
      window.history.state,
      '',
      `${window.location.pathname}${search ? `?${search}` : ''}${window.location.hash}`,
    );
  }, []);

  // Back from the other site's page with this one kept as it was: its buttons work again.
  useEffect(() => {
    const onShow = (event: PageTransitionEvent) => {
      if (event.persisted) setLeaving(null);
    };
    window.addEventListener('pageshow', onShow);
    return () => window.removeEventListener('pageshow', onShow);
  }, []);

  const latest = useRef({ t, loginWith, redirects, candidates, nameOf });
  latest.current = { t, loginWith, redirects, candidates, nameOf };

  // Another site's sign-in came back refused, or at the account's session
  // limit: said, or asked, once the methods are known. A question still open
  // when the page goes is withdrawn (and asked again if the page comes back).
  useEffect(() => {
    if (!returned || !settled || ready === false) return undefined;
    const { t: tr, loginWith: signInWith, redirects: offered, candidates: registered, nameOf: name } = latest.current;
    if (!registered.some((item) => item.id === returned.methodId && isRedirect(item))) {
      setReturned(null);
      return undefined;
    }
    // Offered now: its own words (its namespace is loaded); else the general ones.
    const found = offered.find((item) => item.id === returned.methodId) ?? null;
    const refusal = (code: string) => {
      if (!found) return tr('login.redirectFailedPlain');
      const general = tr('login.redirectFailed', { method: name(found) });
      if (!code || !found.errorKeyPrefix) return general;
      return tr(`${found.errorKeyPrefix}${code}`, { ns: found.ns ?? 'auth', method: name(found), defaultValue: general });
    };
    if (returned.error !== undefined || !found?.resume) {
      setError(refusal(returned.error ?? ''));
      setReturned(null);
      return undefined;
    }
    const resume = found.resume;
    const controller = new AbortController();
    let live = true;
    setSubmitting(true);
    void (async () => {
      let sessionsToEnd = returned.sessionsToEnd ?? 1;
      try {
        for (;;) {
          const replace = await requestConfirm({
            title: tr('login.sessionLimitTitle'),
            description: tr(sessionsToEnd > 1 ? 'login.sessionLimitRedirectMany' : 'login.sessionLimitRedirect', {
              method: name(found),
              count: sessionsToEnd,
            }),
            confirmText: tr(sessionsToEnd > 1 ? 'login.sessionLimitConfirmMany' : 'login.sessionLimitConfirm', { count: sessionsToEnd }),
            cancelText: tr('login.sessionLimitCancel'),
            variant: 'warning',
          }, controller.signal);
          if (!live) return;
          if (!replace) {
            setError(tr('login.sessionLimitCancelled'));
            return;
          }
          try {
            await signInWith(() => resume({ replaceOldestSession: true, sessionsToEnd }));
            return;
          } catch (err) {
            if (!live) return;
            // More would have to end now: asked again with that number.
            const more = atSessionLimit(err);
            if (!more) {
              setError(failureText(err) || refusal(''));
              return;
            }
            sessionsToEnd = more;
          }
        }
      } finally {
        if (live) {
          setSubmitting(false);
          setReturned(null);
        }
      }
    })();
    return () => {
      live = false;
      controller.abort();
    };
  }, [returned, settled, ready]);

  const signInElsewhere = (item: ExtensionRedirectLoginMethod) => {
    if (submitting || checking || leaving) return;
    let address = '';
    try {
      address = item.redirectUrl(safeReturnTo(new URLSearchParams(window.location.search).get('returnTo')));
    } catch (err) {
      console.warn('[login] sign-in address not made', item.id, err);
    }
    if (!address) {
      setError(t('login.redirectFailed', { method: nameOf(item) }));
      return;
    }
    setError(null);
    setLeaving(item.id);
    window.location.assign(address);
  };

  const selectMethod = (key: string) => {
    // Not while a sign-in is under way (here, or on the other site the page is
    // leaving for): its answer belongs to the method it was sent with.
    if (submitting || leaving !== null || key === methodKey) return;
    setMethodKey(key);
    setPassword('');
    setError(null);
    setFieldErrors({});
  };

  const onTabKeyDown = (event: React.KeyboardEvent<HTMLButtonElement>) => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    event.preventDefault();
    if (submitting || leaving !== null) return;
    const index = tabs.indexOf(methodKey);
    const next = tabs[(index + (event.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    selectMethod(next);
    tabRefs.current[next]?.focus();
  };

  const onSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    // Not while the sign-in options are being checked again: the form could change under the request.
    if (submitting || checking || leaving) return;
    const missing = {
      username: username.trim() ? undefined : t('login.usernameRequired'),
      password: password ? undefined : t('login.passwordRequired'),
    };
    setFieldErrors(missing);
    setError(null);
    if (missing.username || missing.password) return;
    setSubmitting(true);
    // What was sent, kept as sent: the form is locked while it is under way,
    // and a second try (at a session limit) repeats this sign-in, not the form.
    const sent = { method, username: method ? username.trim() : username, password };
    // Options go along only when there are any: the second try at a session limit.
    const signIn = (options?: LoginOptions) => (sent.method
      ? loginWith(() => (options
        ? sent.method!.login(sent.username, sent.password, options)
        : sent.method!.login(sent.username, sent.password)))
      : options ? login(sent.username, sent.password, options) : login(sent.username, sent.password));
    try {
      // At the account's session limit the person decides whether its oldest
      // sessions end, as many as the server named; it names a new number (and
      // is asked again) when more would have to end by the time they agree.
      let options: LoginOptions | undefined;
      for (;;) {
        try {
          await signIn(options);
          break;
        } catch (err) {
          const sessionsToEnd = atSessionLimit(err);
          if (!sessionsToEnd || !mounted.current) throw err;
          asking.current = new AbortController();
          const replace = await requestConfirm({
            title: t('login.sessionLimitTitle'),
            description: t(sessionsToEnd > 1 ? 'login.sessionLimitDescriptionMany' : 'login.sessionLimitDescription', {
              username: sent.username.trim(),
              method: sent.method ? label(sent.method.labelKey, sent.method.ns) : t('login.methodLocal'),
              count: sessionsToEnd,
            }),
            confirmText: t(sessionsToEnd > 1 ? 'login.sessionLimitConfirmMany' : 'login.sessionLimitConfirm', { count: sessionsToEnd }),
            cancelText: t('login.sessionLimitCancel'),
            variant: 'warning',
          }, asking.current.signal);
          asking.current = null;
          if (!mounted.current) return;
          if (!replace) {
            setError(t('login.sessionLimitCancelled'));
            return;
          }
          options = { replaceOldestSession: true, sessionsToEnd };
        }
      }
    } catch (err: any) {
      if (!mounted.current) return;
      setError(failureText(err) || t('login.failed'));
    } finally {
      if (mounted.current) setSubmitting(false);
    }
  };

  const cardClass =
    'w-full max-w-md bg-white border border-gray-200 rounded-xl p-6 shadow-sm space-y-4 dark:border-[#4a5563] dark:bg-[#303842] dark:shadow-xl dark:shadow-black/20';

  if (!settled || ready === false) {
    return (
      <AuthLayout>
        <div className={cardClass} role="status" aria-live="polite">
          <div className="flex items-center gap-2 text-sm text-gray-500 dark:text-[#b8c2cc]">
            <Loader2 aria-hidden="true" className="h-4 w-4 animate-spin" />
            {t('login.title', { productName })}
          </div>
        </div>
      </AuthLayout>
    );
  }

  const usernameLabel = method?.usernameLabelKey ? label(method.usernameLabelKey, method.ns) : t('fields.username');
  const usernamePlaceholder = method?.usernamePlaceholderKey
    ? label(method.usernamePlaceholderKey, method.ns)
    : t('fields.usernamePlaceholder');

  return (
    <AuthLayout>
      <form onSubmit={onSubmit} noValidate className={cardClass}>
        <div>
          <h1 className="text-xl font-semibold text-gray-900 dark:text-[#d7dee8]">{t('login.title', { productName })}</h1>
          <p className="text-sm text-gray-500 mt-1 dark:text-[#b8c2cc]">
            {tabs.length > 0 || redirects.length > 0
              ? t('login.descriptionMethods', { productName })
              : t('login.description', { productName })}
          </p>
        </div>
        {tabs.length > 0 && (
          <div role="tablist" aria-label={t('login.methods')} className="flex border-b border-gray-200 dark:border-[#4a5563]">
            {tabs.map((key) => {
              const item = methods.find((candidate) => tabKey(candidate) === key);
              const selected = key === methodKey;
              return (
                <button
                  key={key}
                  ref={(node) => {
                    tabRefs.current[key] = node;
                  }}
                  type="button"
                  role="tab"
                  id={`login-tab-${key}`}
                  aria-selected={selected}
                  aria-controls="login-method-panel"
                  aria-disabled={(submitting || leaving !== null) && !selected ? true : undefined}
                  tabIndex={selected ? 0 : -1}
                  onClick={() => selectMethod(key)}
                  onKeyDown={onTabKeyDown}
                  className={`flex-1 -mb-px border-b-2 px-2 pb-2.5 text-sm font-medium outline-none transition-colors focus-visible:ring-2 focus-visible:ring-blue-500 ${
                    selected
                      ? 'border-slate-900 text-gray-900 dark:border-[#d7dee8] dark:text-[#d7dee8]'
                      : 'border-transparent text-gray-500 hover:text-gray-700 dark:text-[#9aa7b4] dark:hover:text-[#d7dee8]'
                  } ${(submitting || leaving !== null) && !selected ? 'cursor-not-allowed opacity-60' : ''}`}
                >
                  {item ? label(item.labelKey, item.ns) : t('login.methodLocal')}
                </button>
              );
            })}
          </div>
        )}
        <div
          id="login-method-panel"
          role={tabs.length > 0 ? 'tabpanel' : undefined}
          aria-labelledby={tabs.length > 0 ? `login-tab-${methodKey}` : undefined}
          className="space-y-4"
        >
          <div>
            <label htmlFor="login-username" className="text-sm text-gray-700 block mb-1 dark:text-[#d7dee8]">{usernameLabel}</label>
            <input
              id="login-username"
              value={username}
              onChange={(e) => { setUsername(e.target.value); setFieldErrors((prev) => ({ ...prev, username: undefined })); }}
              className="w-full border border-gray-300 rounded-lg px-3 py-2 outline-none focus:border-blue-500 dark:border-[#4a5563] dark:bg-[#252c35] dark:text-[#d7dee8] dark:placeholder:text-[#9aa7b4] dark:focus:border-[#539bf5]"
              placeholder={usernamePlaceholder}
              autoComplete="username"
              readOnly={submitting}
              required
              aria-invalid={fieldErrors.username ? true : undefined}
              aria-describedby={fieldErrors.username ? 'login-username-error' : undefined}
            />
            {fieldErrors.username && (
              <p id="login-username-error" className="mt-1 text-xs text-red-600 dark:text-red-300">{fieldErrors.username}</p>
            )}
          </div>
          <div>
            <label className="text-sm text-gray-700 block mb-1 dark:text-[#d7dee8]">{t('fields.password')}</label>
            {/* Keyed by the method: a password shown in one tab starts hidden in the next. */}
            <PasswordInput
              key={methodKey}
              value={password}
              onChange={(e) => { setPassword(e.target.value); setFieldErrors((prev) => ({ ...prev, password: undefined })); }}
              placeholder={t('fields.passwordPlaceholder')}
              autoComplete="current-password"
              readOnly={submitting}
              required
              aria-invalid={fieldErrors.password ? true : undefined}
              aria-describedby={fieldErrors.password ? 'login-password-error' : undefined}
            />
            {fieldErrors.password && (
              <p id="login-password-error" className="mt-1 text-xs text-red-600 dark:text-red-300">{fieldErrors.password}</p>
            )}
          </div>
          {error && (
            <div className="text-sm text-red-600 bg-red-50 border border-red-200 rounded-lg px-3 py-2 dark:border-red-400/30 dark:bg-red-500/15 dark:text-red-200">
              {error}
            </div>
          )}
          {/* Not while the sign-in options are being checked again: the form could change under the request. */}
          <button
            type="submit"
            disabled={submitting || checking || leaving !== null}
            className="w-full bg-slate-900 text-white rounded-lg py-2.5 font-medium hover:bg-slate-800 disabled:opacity-60 dark:bg-[#46515e] dark:hover:bg-[#5a6573]"
          >
            {submitting ? t('actions.loggingIn') : t('actions.login')}
          </button>
        </div>
        {redirects.length > 0 && (
          <div className="space-y-3">
            <div className="flex items-center gap-3 text-xs text-gray-400 dark:text-[#9aa7b4]" aria-hidden="true">
              <span className="h-px flex-1 bg-gray-200 dark:bg-[#4a5563]" />
              {t('login.or')}
              <span className="h-px flex-1 bg-gray-200 dark:bg-[#4a5563]" />
            </div>
            <div className="space-y-2">
              {redirects.map((item) => {
                const Icon = item.icon;
                const going = leaving === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => signInElsewhere(item)}
                    disabled={submitting || checking || leaving !== null}
                    aria-busy={going ? true : undefined}
                    className="flex w-full items-center justify-center gap-2 rounded-lg border border-gray-300 bg-white px-3 py-2 text-sm font-medium text-gray-700 hover:bg-gray-50 disabled:cursor-not-allowed disabled:opacity-60 dark:border-[#4a5563] dark:bg-[#252c35] dark:text-[#d7dee8] dark:hover:bg-[#3a4450]"
                  >
                    {going ? (
                      <Loader2 aria-hidden="true" className="h-4 w-4 shrink-0 animate-spin" />
                    ) : (
                      Icon && <Icon aria-hidden="true" className="h-4 w-4 shrink-0" />
                    )}
                    <span className="truncate">{going ? t('login.redirecting') : label(item.labelKey, item.ns)}</span>
                  </button>
                );
              })}
            </div>
          </div>
        )}
        {method ? (
          method.hintKey && (
            <div className="text-xs text-center text-gray-500 border-t border-gray-100 pt-3 dark:border-[#4a5563] dark:text-[#b8c2cc]">
              {label(method.hintKey, method.ns)}
            </div>
          )
        ) : (
          <div className="space-y-2 text-xs text-gray-500 border-t border-gray-100 pt-3 dark:border-[#4a5563] dark:text-[#b8c2cc]">
            <div>
              {t('login.recoverUsername', { productName })}
              {' '}
              <code className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-700 dark:bg-[#46515e] dark:text-[#d7dee8]">flocks admin list-users</code>
            </div>
            <div>
              {t('login.recoverPassword')}
              {' '}
              <code className="rounded bg-gray-100 px-1.5 py-0.5 text-gray-700 dark:bg-[#46515e] dark:text-[#d7dee8]">flocks admin generate-one-time-password --username admin</code>
            </div>
          </div>
        )}
        {missed && (
          <div className="text-xs text-center text-gray-500 dark:text-[#b8c2cc]">
            {t('login.methodsMissed')}
            {' '}
            <button
              type="button"
              onClick={retry}
              disabled={checking || submitting || leaving !== null}
              className="text-blue-600 hover:underline disabled:opacity-60 dark:text-[#539bf5]"
            >
              {checking ? t('login.methodsChecking') : t('login.methodsRetry')}
            </button>
          </div>
        )}
      </form>
    </AuthLayout>
  );
}
