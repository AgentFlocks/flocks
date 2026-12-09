import type { LocalUser } from '@/api/auth';
import type { LoginOptions } from '@/contexts/authState';
import type { ReleaseUpdateSource } from '@/utils/releaseUpdate';
import type { ComponentType } from 'react';
import type { MessagePart } from '@/types';
import { Crown, KeyRound, type LucideIcon } from 'lucide-react';

/**
 * Build-time WebUI extension registry.
 *
 * This module is the default implementation: the open edition's own entries,
 * which are the way to the enterprise edition (the Flocks Pro page, where a
 * machine with the Python enterprise package of before is moved to the new
 * one). A private build points the `@ext/registry` alias at its own
 * implementation of {@link WebUIExtensionRegistry} through the
 * `WEBUI_EXTENSION_REGISTRY` environment variable (see `vite.config.ts`), and
 * none of these entries is in that build. The application only ever reads the
 * registry through the alias, so it never knows which implementation it was
 * built with.
 */

export type ExtensionModule = { default: ComponentType<any> };
export type ExtensionLoader = () => Promise<ExtensionModule>;

export interface ExtensionRoute {
  /** Route path relative to the router root, e.g. `"reports/callback"`. */
  path: string;
  /** Lazy loader for the page component (code-split like every other page). */
  load: ExtensionLoader;
  /** Redirect non-admin users to `/` instead of rendering. */
  adminOnly?: boolean;
  /** i18n namespaces to preload before the page renders. */
  i18nNamespaces?: string[];
  /**
   * `settings` counts the route (and the paths under it) as system settings:
   * the sidebar shows the settings menu there and no module remembers it as
   * its last page, so a one-time page such as a sign-in callback is never
   * opened again by switching modules.
   */
  area?: 'settings';
}

export interface ExtensionNavItem {
  id: string;
  href: string;
  /** Translation key for the label; interpolates `{{productName}}`. */
  labelKey: string;
  /** Namespace of `labelKey` (default `nav`). Must be bundled synchronously for sidebar items. */
  ns?: string;
  icon: LucideIcon;
  adminOnly?: boolean;
  order?: number;
  /**
   * `sidebar` (default) appends to the Agent workshop's tools and models group;
   * `accountMenu` adds an entry to the account dropdown.
   */
  placement?: 'sidebar' | 'accountMenu';
  /** `accountMenu` entries only: draw the row as a framed call-to-action. */
  highlight?: boolean;
  /** `accountMenu` entries only: short tag at the end of the row (e.g. `NEW`). */
  badge?: string;
  /**
   * `accountMenu` entries only: how the tag is drawn. `action` (default) in the product's action colour,
   * `pro` as the enterprise edition's gold PRO mark.
   */
  badgeTone?: 'action' | 'pro';
  /**
   * `accountMenu` entries only: open this component in a dialog over the current page instead of
   * following `href`. It is given `onClose`; `href` stays the page the dialog may send people on to.
   */
  dialog?: ExtensionDialog;
}

/** A dialog an account-menu entry opens (see {@link ExtensionNavItem.dialog}). */
export interface ExtensionDialog {
  load: () => Promise<{ default: ComponentType<{ onClose: () => void }> }>;
  /** i18n namespaces to preload before the dialog renders. */
  i18nNamespaces?: string[];
}

export interface ExtensionSettingsGate {
  /** Resolve `false` to hide the section (evaluated once per settings visit). */
  check: () => Promise<boolean>;
  /** Window event names that trigger a re-check while the settings page is open. */
  refreshOn?: string[];
}

export interface ExtensionSettingsSection {
  /** Section id, also the URL segment (`/settings/<id>`). Reusing a default id replaces that default section. */
  id: string;
  group: 'preferences' | 'data' | 'system';
  labelKey: string;
  ns?: string;
  icon: LucideIcon;
  adminOnly?: boolean;
  order?: number;
  load: ExtensionLoader;
  i18nNamespaces?: string[];
  gate?: ExtensionSettingsGate;
}

export type SlotName =
  /** The session composer's toolbar; context `{ sessionId, onSessionStart }`, see SessionSettingsSlotContext. */
  | 'session.settings'
  | 'channel.settings'
  | 'chat.composer'
  /** Replaces the account list on the account-management settings page. */
  | 'settings.account'
  /** Next to a scene suite's state badge; context `{ suite }` (a HubSceneSuite). */
  | 'sceneSuites.badges'
  /** Under a scene suite's versions; context `{ suite, awaitingLaunch }`. */
  | 'sceneSuites.notice'
  /** Action on a scene suite an extension locked; context `{ suiteId, reason, suite }` (the suite's lockReason). */
  | 'sceneSuites.lockedAction'
  /** The scene manager's toolbar, after refresh (e.g. 创建/上传场景); context `{ refresh }`. */
  | 'sceneSuites.createAction'
  /** The action bar of a scene's detail drawer (e.g. 导出场景包); context `{ suite, detail }`. */
  | 'sceneSuites.detailActions'
  /**
   * In place of a scene an extension locked, or one missing because its suite
   * is locked; context `{ workspaceId, suiteId, reason, suite }`. Without a
   * registration a generic notice is shown.
   */
  | 'workspace.lockedNotice';

/**
 * Work a `session.settings` component needs done on a new session before its
 * first prompt. It is called the moment that first message is sent, before
 * the session exists, so it can take what the sender had picked then; the
 * function it returns runs once the session is created (even if the page has
 * moved on meanwhile), and a rejection stops the prompt from being sent.
 */
export type SessionStartHook = () => ((sessionId: string) => Promise<void>) | void;

/**
 * What the session page hands to `session.settings` components. A component
 * registers its SessionStartHook through `onSessionStart` and calls the
 * returned function to withdraw it.
 */
export interface SessionSettingsSlotContext extends Record<string, unknown> {
  sessionId: string | null;
  onSessionStart: (hook: SessionStartHook) => () => void;
}

/** Optional composer tools can hold the draft while an asynchronous input is active. */
export interface ChatComposerSlotContext extends Record<string, unknown> {
  sessionId: string | null | undefined;
  input: string;
  setInput: (value: string) => void;
  disabled: boolean;
  setBusy: (owner: string, busy: boolean) => void;
}

export interface ExtensionSlotComponent {
  id: string;
  slot: SlotName;
  component: ComponentType<{ context: Record<string, unknown> }>;
  order?: number;
}

/**
 * A card a chat conversation draws for a tool's call instead of the plain tool
 * step (the way an extension's own Rex tools show upload, confirmation or
 * result cards). ``isCard`` picks which calls of the tool are cards; without
 * it every call is.
 */
export interface ExtensionChatToolCard {
  id: string;
  tool: string;
  isCard?: (part: MessagePart) => boolean;
  component: ComponentType<{ part: MessagePart }>;
}

export type ExtensionI18nResource =
  | Record<string, unknown>
  | (() => Promise<{ default: Record<string, unknown> }>);

export interface ExtensionI18nResources {
  [language: string]: { [namespace: string]: ExtensionI18nResource };
}

interface ExtensionLoginMethodBase {
  /** One id among all the login methods, of either kind. */
  id: string;
  /** Tab or button label, in namespace `ns` (default `auth`). */
  labelKey: string;
  ns?: string;
  order?: number;
  /** Offered while this resolves true (asked once when the page opens; a rejection counts as false). */
  available: () => Promise<boolean>;
}

/**
 * A way of signing in beside the local account, with an account name and a
 * password: the login page offers it as a tab. `login` signs in and resolves
 * to the account, its session cookie set by the server; a rejection carries
 * the message to show, as the local sign-in's does. A 409 whose message is
 * `{ code: 'session_limit', message, sessions_to_end }` makes the page ask the
 * person whether to end the account's oldest sessions (`sessions_to_end` of
 * them), and sign in again with `options.replaceOldestSession` and
 * `options.sessionsToEnd` (that number) when they agree; a method sends both
 * on, and a backend that would now have to end more answers 409 again.
 */
export interface ExtensionFormLoginMethod extends ExtensionLoginMethodBase {
  kind?: 'form';
  /** The account field's label and placeholder; the local ones when unset. */
  usernameLabelKey?: string;
  usernamePlaceholderKey?: string;
  /** A line under the form, such as where to get an account. */
  hintKey?: string;
  login: (username: string, password: string, options?: LoginOptions) => Promise<LocalUser>;
}

/**
 * A way of signing in on another site: the login page offers it as a button
 * under the form, which sends the browser to `redirectUrl(returnTo)` (a page
 * of this site's to go to once signed in). The backend sends the browser
 * back: signed in (its session cookie set), to that page; otherwise to the
 * login page with `login_method=<id>` and either
 * - `login_error=<code>`: the page shows `<errorKeyPrefix><code>` (namespace
 *   `ns`, given `method`: the method's name), or a general message when it has
 *   none for the code;
 * - `login_pending=session_limit&sessions_to_end=<n>`: the account is at its
 *   session limit. The page asks the person, as for a tab's sign-in, and calls
 *   `resume({ replaceOldestSession: true, sessionsToEnd })` when they agree:
 *   it resolves to the account or rejects as `login` does (a 409
 *   `session_limit` asks again).
 */
export interface ExtensionRedirectLoginMethod extends ExtensionLoginMethodBase {
  kind: 'redirect';
  /** The method's name in messages (such as the platform's); the label when unset. */
  nameKey?: string;
  /** Drawn before the label. */
  icon?: ComponentType<{ className?: string; 'aria-hidden'?: boolean | 'true' | 'false' }>;
  redirectUrl: (returnTo: string) => string;
  errorKeyPrefix?: string;
  resume?: (options: LoginOptions) => Promise<LocalUser>;
}

export type ExtensionLoginMethod = ExtensionFormLoginMethod | ExtensionRedirectLoginMethod;

export interface WebUIExtensionRegistry {
  routes: ExtensionRoute[];
  navItems: ExtensionNavItem[];
  settingsSections: ExtensionSettingsSection[];
  slots: ExtensionSlotComponent[];
  /** Ways of signing in beside the local account (login page tabs, and buttons for another site's sign-in). */
  loginMethods?: ExtensionLoginMethod[];
  /** Cards chat conversations draw for this extension's tools. */
  chatToolCards?: ExtensionChatToolCard[];
  /**
   * Extra locale resources. A namespace the application bundles up-front
   * (`common`, `nav`, `home`, `auth`, `webuiContractPage`) should be given as a
   * plain object so it is merged before first paint; other namespaces may be
   * lazy loaders and are merged over the built-in bundle when that namespace
   * loads.
   */
  i18n: ExtensionI18nResources;
  /**
   * Update channel reported to `/api/update/check`. Left unset, the application
   * asks for the default channel.
   */
  updateChannel?: string;
  /** A build whose releases its own core installs: how the update dialog applies one. */
  releaseUpdate?: ReleaseUpdateSource;
}

const registry: WebUIExtensionRegistry = {
  routes: [
    {
      // The Console sign-in returns the browser here after the exchange.
      path: 'flockspro-upgrade/callback',
      load: () => import('../pages/FlocksproUpgrade/Callback'),
      adminOnly: true,
      i18nNamespaces: ['flockspro'],
      area: 'settings',
    },
  ],
  navItems: [
    {
      // Where it has always been: the account menu's framed row, with no tag here: the gold PRO mark
      // says an install runs the enterprise edition. It opens the quick licence dialog (apply, or import
      // a licence file) over the page; a machine that has a licence goes on to the Flocks Pro page.
      id: 'flockspro-upgrade',
      href: '/settings/flockspro',
      labelKey: 'flocksproUpgrade',
      icon: Crown,
      adminOnly: true,
      placement: 'accountMenu',
      order: 0,
      highlight: true,
      dialog: {
        load: () => import('../pages/FlocksproUpgrade/QuickDialog'),
        i18nNamespaces: ['flockspro'],
      },
    },
  ],
  settingsSections: [
    {
      id: 'flockspro',
      group: 'system',
      labelKey: 'flocksproLicence',
      icon: KeyRound,
      adminOnly: true,
      order: 40,
      load: () => import('../pages/FlocksproUpgrade'),
      i18nNamespaces: ['flockspro'],
    },
  ],
  slots: [],
  loginMethods: [],
  i18n: {
    // The labels are drawn before any page chunk loads: plain objects into `nav`.
    'en-US': {
      nav: { flocksproUpgrade: 'Flocks Pro', flocksproLicence: 'Flocks Pro licence' },
      flockspro: () => import('../locales/en-US/flockspro.json'),
    },
    'zh-CN': {
      nav: { flocksproUpgrade: 'Flocks Pro', flocksproLicence: 'Flocks Pro 授权' },
      flockspro: () => import('../locales/zh-CN/flockspro.json'),
    },
  },
};

export default registry;
