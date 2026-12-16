import { useContext, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { ThemeContext, type ThemeMode } from '@/contexts/ThemeContext';
import { Link, useLocation, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import {
  Bell,
  Blocks,
  BookOpen,
  CircleHelp,
  Keyboard,
  ListTodo,
  Menu,
  MessageSquareWarning,
  Languages,
  Monitor,
  Sun,
  Moon,
  Check,
  ShieldCheck,
  UserCog,
  type LucideIcon,
} from 'lucide-react';
import type { UserNotification } from '@/api/notifications';
import AccessTodoCards from '@/components/pluginAccess/AccessTodoCards';
import type { NavWorkspaceId } from '@/utils/navPartitions';
import WorkspaceModuleNav, { type HeaderWorkspace } from './WorkspaceModuleNav';
export type { HeaderWorkspace } from './WorkspaceModuleNav';
import HeaderMenu, { MENU_ITEM_CLASS, MENU_LABEL_CLASS, MENU_SEPARATOR_CLASS } from './HeaderMenu';

export const DOCS_URL = 'https://agentflocks.github.io/flocks-docs/';
export const FEEDBACK_URL = 'https://github.com/AgentFlocks/flocks/issues';

interface WorkspaceHeaderProps {
  productName: string;
  /** Without a logo the mark shows the product name's initial. */
  logoUrl?: string | null;
  workspaces: HeaderWorkspace[];
  /** Null while navigation data is loading. */
  currentWorkspace: NavWorkspaceId | null;
  onSelectWorkspace: (id: NavWorkspaceId) => void;
  hasUnseenSuites: boolean;
  /** A scene opened in a browser tab of its own: neither the module tabs nor what follows them. */
  modulesHidden?: boolean;
  /**
   * Shown right after the module tabs (the scene pin menu). Words in it marked
   * `group-data-[crowded]/modules:hidden` give way to the tabs when both do not fit.
   */
  moduleActions?: ReactNode;
  notifications: UserNotification[];
  onOpenNotification: (notification: UserNotification) => void;
  taskCounts?: { running: number; queued: number } | null;
  /** Plugin access requests waiting for this user (0 while the plugin rules are off). */
  accessPending?: number;
  /**
   * The plugin rules are on: the v0.5 prototype's pill to the accounts, roles
   * and groups (inside the settings it leads back to the plugin hub), and the
   * bell as its 通知与待办 — a count, the to-dos as cards, the approvals list.
   */
  accessLinks?: boolean;
  onOpenShortcuts: () => void;
  onOpenMobileNav: () => void;
}

// The prototype's header-pill: hidden on a phone, the icon alone up to 1024px.
const PILL_CLASS =
  'mr-1 hidden h-8 shrink-0 items-center gap-1.5 rounded-lg border border-ui-border bg-ui-subtle px-2 text-[12.5px] font-medium text-ui-secondary transition-colors hover:bg-ui-hover hover:text-ui-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus sm:inline-flex lg:px-2.5 [&_svg]:stroke-[1.75]';

const ICON_BUTTON_CLASS =
  'relative flex h-8 w-8 shrink-0 sm:h-9 sm:w-9 items-center justify-center rounded-lg text-ui-secondary transition-colors hover:bg-ui-hover hover:text-ui-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus [&_svg]:stroke-[1.75]';

/**
 * Whether the module tabs and the actions after them, words included, are wider
 * than the room they share. The actions' full width is read only while their
 * words show, so hiding the words cannot turn this back off.
 */
function useModulesCrowded(enabled: boolean) {
  const boxRef = useRef<HTMLDivElement>(null);
  const actionsRef = useRef<HTMLDivElement>(null);
  const fullActionsWidth = useRef(0);
  const crowdedRef = useRef(false);
  const [crowded, setCrowded] = useState(false);

  useLayoutEffect(() => {
    const box = boxRef.current;
    const actions = actionsRef.current;
    // The row of tabs inside the nav: as wide as the tabs even when the nav clips them,
    // so pinning or reordering a tab resizes it whatever room the nav has left.
    const tabs = box?.querySelector<HTMLElement>('[data-module-tabs]');
    if (!enabled || !box || !actions || !tabs) return undefined;
    const measure = () => {
      if (!crowdedRef.current) fullActionsWidth.current = actions.getBoundingClientRect().width;
      const next = tabs.getBoundingClientRect().width + fullActionsWidth.current > box.getBoundingClientRect().width;
      crowdedRef.current = next;
      setCrowded(next);
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(measure);
    [box, tabs, actions].forEach((element) => observer.observe(element));
    return () => observer.disconnect();
  }, [enabled]);

  return { boxRef, actionsRef, crowded: enabled && crowded };
}

/**
 * The bar above sidebar and content: product name, module navigation,
 * display preferences, notifications and help.
 */
export default function WorkspaceHeader({
  productName,
  logoUrl,
  workspaces,
  currentWorkspace,
  onSelectWorkspace,
  hasUnseenSuites,
  modulesHidden = false,
  moduleActions,
  notifications,
  onOpenNotification,
  taskCounts,
  accessPending = 0,
  accessLinks = false,
  onOpenShortcuts,
  onOpenMobileNav,
}: WorkspaceHeaderProps) {
  const { t, i18n } = useTranslation('nav');
  const { mode, setTheme } = useContext(ThemeContext);
  const ThemeIcon = mode === 'system' ? Monitor : mode === 'dark' ? Moon : Sun;
  const themeOptions: { mode: ThemeMode; label: string; icon: LucideIcon }[] = [
    { mode: 'system', label: t('systemTheme'), icon: Monitor },
    { mode: 'light', label: t('lightTheme'), icon: Sun },
    { mode: 'dark', label: t('darkTheme'), icon: Moon },
  ];
  const navigate = useNavigate();
  const inSettings = /^\/settings(\/|$)/.test(useLocation().pathname);
  const activeTasks = (taskCounts?.running ?? 0) + (taskCounts?.queued ?? 0);
  const hasUnread = notifications.length > 0 || activeTasks > 0 || accessPending > 0;
  // The prototype's .notif-dot: how many to-dos and notifications wait, on the bell.
  const todoCount = accessLinks ? accessPending + notifications.length : 0;
  const brandInitial = (productName.trim().charAt(0) || 'F').toUpperCase();
  const modules = useModulesCrowded(!modulesHidden);

  return (
    <header
      data-workspace-header
      className="fixed inset-x-0 top-0 z-50 flex h-14 items-center gap-1 border-b border-ui-border bg-ui-surface px-2 sm:gap-3 sm:px-5 lg:gap-0 lg:pl-0"
    >
      <button
        type="button"
        onClick={onOpenMobileNav}
        className={`${ICON_BUTTON_CLASS} lg:hidden max-md:shrink-0`}
        aria-label={t('openNav')}
        title={t('openNav')}
      >
        <Menu className="h-5 w-5" />
      </button>

      <Link to="/" className="flex min-w-0 shrink-0 items-center gap-2 rounded-lg focus:outline-none focus-visible:ring-2 focus-visible:ring-ui-focus lg:w-[calc(var(--sidebar-expanded-width)-1px)] lg:px-5" title={productName}>
        {logoUrl ? (
          <img src={logoUrl} alt="" aria-hidden="true" data-brand-logo className="h-8 w-8 shrink-0 object-contain" />
        ) : (
          <span aria-hidden="true" className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-red-600 text-base font-semibold text-white sm:flex">
            {brandInitial}
          </span>
        )}
        <span className="hidden min-w-0 max-w-[9rem] truncate sm:inline text-lg font-semibold tracking-tight text-ui-text sm:max-w-[14rem] sm:text-xl">
          {productName}
        </span>
      </Link>


      {!modulesHidden && <div className="h-6 shrink-0 border-l border-ui-border" aria-hidden="true" />}

      {/* The tabs scroll when they do not fit; what follows them stays in view, next to them, and drops its words. */}
      <div ref={modules.boxRef} data-crowded={modules.crowded || undefined} className="group/modules flex h-full min-w-0 flex-1 items-center">
        {!modulesHidden && (
          <>
            <WorkspaceModuleNav
              workspaces={workspaces}
              currentWorkspace={currentWorkspace}
              onSelectWorkspace={onSelectWorkspace}
              hasUnseenSuites={hasUnseenSuites}
            />
            {/* Never squeezed: on a phone a shrunk menu wrapper let its button slide under the controls on the right. */}
            <div ref={modules.actionsRef} className="flex shrink-0 items-center">{moduleActions}</div>
          </>
        )}
      </div>

      <div className="flex shrink-0 items-center sm:gap-0.5 lg:ml-3">
        {accessLinks && !modulesHidden && (inSettings ? (
          <Link to="/hub" className={PILL_CLASS} title={t('backToHub')} aria-label={t('pluginHub')} data-testid="header-hub-link">
            <Blocks className="h-3.5 w-3.5 shrink-0" />
            <span className="hidden lg:inline">{t('pluginHub')}</span>
          </Link>
        ) : (
          <Link to="/settings/account" className={PILL_CLASS} title={t('accountsAndGroupsTip')} aria-label={t('accountsAndGroups')} data-testid="header-accounts-link">
            <UserCog className="h-3.5 w-3.5 shrink-0" />
            <span className="hidden lg:inline">{t('accountsAndGroups')}</span>
          </Link>
        ))}
        <HeaderMenu label={t('language')} align="right" menuClassName="w-40" triggerClassName={ICON_BUTTON_CLASS} trigger={<Languages className="h-[18px] w-[18px]" />}>
          {(close) => (
            <>
              <div className={MENU_LABEL_CLASS}>{t('language')}</div>
              {[{ code: 'zh-CN', label: '简体中文' }, { code: 'en-US', label: 'English' }].map((language) => {
                const selected = i18n.language.startsWith(language.code.slice(0, 2));
                return (
                  <button key={language.code} type="button" role="menuitemradio" aria-checked={selected} className={MENU_ITEM_CLASS}
                    onClick={() => { void i18n.changeLanguage(language.code); close(true); }}>
                    <span className="flex-1">{language.label}</span>
                    {selected && <Check className="h-4 w-4" />}
                  </button>
                );
              })}
            </>
          )}
        </HeaderMenu>

        <HeaderMenu label={t('theme')} align="right" menuClassName="w-40" triggerClassName={ICON_BUTTON_CLASS} trigger={<ThemeIcon className="h-[18px] w-[18px]" />}>
          {(close) => (
            <>
              <div className={MENU_LABEL_CLASS}>{t('theme')}</div>
              {themeOptions.map((option) => (
                <button key={option.mode} type="button" role="menuitemradio" aria-checked={mode === option.mode} className={MENU_ITEM_CLASS}
                  onClick={() => { setTheme(option.mode); close(true); }}>
                  <option.icon className="h-4 w-4 shrink-0" />
                  <span className="flex-1">{option.label}</span>
                  {mode === option.mode && <Check className="h-4 w-4" />}
                </button>
              ))}
            </>
          )}
        </HeaderMenu>

        <HeaderMenu
          label={t('notifications')}
          align="right"
          menuClassName={accessLinks ? 'w-[350px]' : 'w-80'}
          triggerClassName={ICON_BUTTON_CLASS}
          trigger={(
            <>
              <Bell className="h-[18px] w-[18px]" />
              {todoCount > 0 ? (
                <span
                  data-notification-count
                  className="absolute right-0.5 top-0.5 inline-flex h-[15px] min-w-[15px] items-center justify-center rounded-full bg-ui-action px-1 text-[10px] font-semibold leading-none text-ui-on-action ring-2 ring-ui-surface"
                >
                  {todoCount > 99 ? '99+' : todoCount}
                </span>
              ) : hasUnread && (
                <span data-notification-dot className="absolute right-2 top-2 h-2 w-2 rounded-full bg-red-500 ring-2 ring-ui-surface" />
              )}
            </>
          )}
        >
          {(close) => (
            <>
              <div className={MENU_LABEL_CLASS}>{accessLinks ? t('accessTodos', { count: todoCount }) : t('notifications')}</div>
              {accessLinks && <AccessTodoCards />}
              {activeTasks > 0 && (
                <button
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    close();
                    navigate('/tasks');
                  }}
                  className={MENU_ITEM_CLASS}
                >
                  <ListTodo className="h-4 w-4 shrink-0 text-ui-secondary" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate">{t('tasksInProgress', { count: activeTasks })}</span>
                    <span className="block text-xs text-ui-muted">{t('viewTaskCenter')}</span>
                  </span>
                </button>
              )}
              {notifications.map((notification) => (
                <button
                  key={notification.id}
                  type="button"
                  role="menuitem"
                  onClick={() => {
                    close();
                    onOpenNotification(notification);
                  }}
                  className={MENU_ITEM_CLASS}
                >
                  <Bell className="h-4 w-4 shrink-0 self-start text-ui-secondary" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-medium">{notification.title}</span>
                    {notification.summary && (
                      <span className="line-clamp-2 block text-xs text-ui-muted">{notification.summary}</span>
                    )}
                  </span>
                </button>
              ))}
              {!accessLinks && !hasUnread && (
                <p className="px-2.5 py-3 text-sm text-ui-muted">{t('noNotifications')}</p>
              )}
              {accessLinks && (
                <>
                  <div className={MENU_SEPARATOR_CLASS} />
                  <button
                    type="button"
                    role="menuitem"
                    data-testid="access-approvals-link"
                    onClick={() => {
                      close();
                      navigate('/settings/plugin-access');
                    }}
                    className={MENU_ITEM_CLASS}
                  >
                    <ShieldCheck className="h-4 w-4 shrink-0 text-ui-secondary" />
                    <span className="min-w-0 flex-1 truncate">{t('openAccessApprovals')}</span>
                  </button>
                </>
              )}
            </>
          )}
        </HeaderMenu>

        <HeaderMenu
          label={t('help')}
          align="right"
          menuClassName="w-60"
          triggerClassName={ICON_BUTTON_CLASS}
          trigger={<CircleHelp className="h-[18px] w-[18px]" />}
        >
          {(close) => (
            <>
              <div className={MENU_LABEL_CLASS}>{t('helpAndSupport')}</div>
              <a href={DOCS_URL} target="_blank" rel="noopener noreferrer" role="menuitem" onClick={() => close()} className={MENU_ITEM_CLASS}>
                <BookOpen className="h-4 w-4 shrink-0 text-ui-secondary" />
                {t('helpDocs')}
              </a>
              <button
                type="button"
                role="menuitem"
                onClick={() => {
                  close();
                  onOpenShortcuts();
                }}
                className={MENU_ITEM_CLASS}
              >
                <Keyboard className="h-4 w-4 shrink-0 text-ui-secondary" />
                {t('helpShortcuts')}
              </button>
              <a href={FEEDBACK_URL} target="_blank" rel="noopener noreferrer" role="menuitem" onClick={() => close()} className={MENU_ITEM_CLASS}>
                <MessageSquareWarning className="h-4 w-4 shrink-0 text-ui-secondary" />
                {t('helpFeedback')}
              </a>
            </>
          )}
        </HeaderMenu>
      </div>
    </header>
  );
}
