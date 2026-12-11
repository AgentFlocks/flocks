import { act, render, screen } from '@testing-library/react';
import i18next, { type BackendModule } from 'i18next';
import { I18nextProvider, initReactI18next } from 'react-i18next';
import { afterEach, describe, expect, it, vi } from 'vitest';

import LoginPage, { PROBE_TIMEOUT_MS } from './index';

// The real i18n loading path: an i18next instance whose backend serves `auth`
// and misbehaves for the extensions' own namespaces.
const { registry } = vi.hoisted(() => ({ registry: { loginMethods: [] as unknown[] } }));

vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ login: vi.fn(), loginWith: vi.fn() }) }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => ({ productName: 'Flocks' }) }));
vi.mock('@/components/layout/AuthLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('@ext/registry', () => ({ default: registry }));

const AUTH = {
  login: {
    title: '登录 {{productName}}',
    description: '使用本地账号登录 {{productName}}',
    descriptionMethods: '请选择登录方式，进入 {{productName}}',
    methodLocal: '本地账号',
    methods: '登录方式',
    methodsMissed: '有登录方式没有及时响应。',
    methodsRetry: '重新检查',
    methodsChecking: '正在检查…',
  },
  fields: { username: '用户名', password: '密码', passwordPlaceholder: '请输入密码', usernamePlaceholder: '请输入用户名' },
  actions: { login: '登录', loggingIn: '登录中…' },
};

const backend: BackendModule = {
  type: 'backend',
  init() {},
  read(_language, namespace, callback) {
    if (namespace === 'auth') {
      callback(null, AUTH);
    } else if (namespace === 'hangs') {
      // never answers
    } else if (namespace === 'throws') {
      throw new Error('the language pack loader exploded');
    } else {
      callback(null, { tab: '目录账号' });
    }
  },
};

async function instance() {
  const i18n = i18next.createInstance();
  await i18n.use(backend).use(initReactI18next).init({
    lng: 'zh-CN',
    fallbackLng: false,
    ns: ['auth'],
    defaultNS: 'auth',
    interpolation: { escapeValue: false },
    react: { useSuspense: false },
  });
  return i18n;
}

const method = (id: string, ns: string) => ({
  id,
  ns,
  labelKey: 'tab',
  available: () => Promise.resolve(true),
  login: vi.fn(),
});

describe('LoginPage with real i18n loading', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  it('shows the local form when an extension language pack hangs or its loader throws', async () => {
    registry.loginMethods = [method('hanging', 'hangs'), method('broken', 'throws')];
    const i18n = await instance();
    vi.useFakeTimers();
    render(<I18nextProvider i18n={i18n}><LoginPage /></I18nextProvider>);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(PROBE_TIMEOUT_MS);
    });
    expect(screen.getByText('使用本地账号登录 Flocks')).toBeInTheDocument();
    expect(screen.getByLabelText('用户名')).toBeInTheDocument();
    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: '重新检查' })).toBeInTheDocument();
  });

  it('labels a method from its own namespace once it loads', async () => {
    registry.loginMethods = [method('directory', 'vendor')];
    const i18n = await instance();
    vi.useFakeTimers();
    render(<I18nextProvider i18n={i18n}><LoginPage /></I18nextProvider>);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10);
    });
    expect(screen.getAllByRole('tab').map((node) => node.textContent)).toEqual(['本地账号', '目录账号']);
  });
});
