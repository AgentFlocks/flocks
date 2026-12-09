import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import UpgradeFailureDetails from './UpgradeFailureDetails';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({ t: (key: string, options?: { defaultValue?: string }) => options?.defaultValue ?? key }),
}));

type Saved = [object, string, PropertyDescriptor | undefined];
let saved: Saved[] = [];

/** Like a page opened as http://IP:port: no secure context, so the browser gives it no navigator.clipboard. */
function plainHttpPage(copied: string[], result = true) {
  const replace = (target: object, name: string, value: unknown) => {
    saved.push([target, name, Object.getOwnPropertyDescriptor(target, name)]);
    Object.defineProperty(target, name, { configurable: true, value });
  };
  replace(window, 'isSecureContext', false);
  replace(navigator, 'clipboard', undefined);
  replace(document, 'execCommand', vi.fn((command: string) => {
    const field = document.activeElement as HTMLTextAreaElement;
    copied.push(field.value.slice(field.selectionStart, field.selectionEnd));
    return command === 'copy' && result;
  }));
}

beforeEach(() => {
  saved = [];
});

afterEach(() => {
  for (const [target, name, descriptor] of saved.reverse()) {
    if (descriptor) Object.defineProperty(target, name, descriptor);
    else delete (target as Record<string, unknown>)[name];
  }
});

const failure = { step: 'install', reason: 'disk full', exitCode: 3, logPath: '/var/log/flocks/upgrade.log', logTail: ['line 1', 'line 2'] };

describe('UpgradeFailureDetails', () => {
  it('copies the failure on a page opened over plain http', async () => {
    const copied: string[] = [];
    plainHttpPage(copied);
    render(<UpgradeFailureDetails failure={failure} />);
    fireEvent.click(screen.getByRole('button', { name: 'failure.copy' }));
    expect(await screen.findByRole('button', { name: 'failure.copied' })).toBeInTheDocument();
    expect(copied).toHaveLength(1);
    expect(copied[0]).toContain('disk full');
    expect(copied[0]).toContain('/var/log/flocks/upgrade.log');
    expect(copied[0]).toContain('line 1\nline 2');
    expect(document.querySelectorAll('textarea')).toHaveLength(0);
  });

  it('does not claim it copied when the browser refused', async () => {
    plainHttpPage([], false);
    render(<UpgradeFailureDetails failure={failure} />);
    fireEvent.click(screen.getByRole('button', { name: 'failure.copy' }));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(screen.getByRole('button', { name: 'failure.copy' })).toBeInTheDocument();
  });
});
