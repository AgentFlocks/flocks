import { StrictMode } from 'react';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ConfirmProvider } from '@/components/common/ConfirmDialog';
import LoginPage from './index';

// The login page with the product's own confirm dialog (not a stand-in).
const { login, registry } = vi.hoisted(() => ({ login: vi.fn(), registry: { loginMethods: [] as unknown[] } }));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string) => key, ready: true, i18n: { loadNamespaces: vi.fn(), hasLoadedNamespace: () => true } }),
}));
vi.mock('@/contexts/AuthContext', () => ({ useAuth: () => ({ login, loginWith: vi.fn() }) }));
vi.mock('@/contexts/ProductNameContext', () => ({ useProductName: () => ({ productName: 'Flocks' }) }));
vi.mock('@/components/layout/AuthLayout', () => ({ default: ({ children }: { children: React.ReactNode }) => <>{children}</> }));
vi.mock('@ext/registry', () => ({ default: registry }));

const originalShowModal = HTMLDialogElement.prototype.showModal;

beforeEach(() => {
  login.mockReset();
  // jsdom has no top layer: open the element as a browser would.
  HTMLDialogElement.prototype.showModal = function showModal(this: HTMLDialogElement) {
    this.setAttribute('open', '');
  };
});

afterEach(() => {
  HTMLDialogElement.prototype.showModal = originalShowModal;
});

const submit = (user: string, pass: string) => {
  fireEvent.change(screen.getByLabelText('fields.username'), { target: { value: user } });
  fireEvent.change(screen.getByPlaceholderText('fields.passwordPlaceholder'), { target: { value: pass } });
  fireEvent.click(screen.getByRole('button', { name: /actions\.login|actions\.loggingIn/ }));
};

describe('LoginPage with the product confirm dialog', () => {
  it('recovers from a failed sign-in under StrictMode', async () => {
    login.mockRejectedValue(Object.assign(new Error('400'), { response: { status: 400, data: { message: '用户名或密码错误' } } }));
    render(<StrictMode><ConfirmProvider><LoginPage /></ConfirmProvider></StrictMode>);
    submit('mia', 'wrong');
    expect(await screen.findByText('用户名或密码错误')).toBeInTheDocument();
    expect(screen.getByLabelText('fields.username')).not.toHaveAttribute('readonly');
    expect(screen.getByRole('button', { name: 'actions.login' })).not.toBeDisabled();
  });

  it('asks under StrictMode too, and withdraws the question when the page goes', async () => {
    login.mockRejectedValue(Object.assign(new Error('409'), {
      response: { status: 409, data: { message: { code: 'session_limit', message: '已达上限' } } },
    }));
    function Page({ show }: { show: boolean }) {
      return <StrictMode><ConfirmProvider>{show ? <LoginPage /> : <p>elsewhere</p>}</ConfirmProvider></StrictMode>;
    }
    const { rerender } = render(<Page show />);
    submit('mia', 'secret');
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('login.sessionLimitTitle');
    await act(async () => rerender(<Page show={false} />));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument());
    expect(screen.getByText('elsewhere')).toBeInTheDocument();
    expect(login).toHaveBeenCalledTimes(1);
  });
});
