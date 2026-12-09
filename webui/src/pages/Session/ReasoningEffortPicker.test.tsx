import { useState } from 'react';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

import type { ReasoningEffortOptions } from '@/types';
import type { ReasoningEffortChoice } from '@/utils/sessionReasoningEffort';
import ReasoningEffortPicker from './ReasoningEffortPicker';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, values?: { level?: string }) => (values?.level ? `${key}[${values.level}]` : key),
  }),
}));

function options(changes: Partial<ReasoningEffortOptions> = {}): ReasoningEffortOptions {
  return {
    levels: ['low', 'medium', 'high', 'xhigh'],
    configured: null,
    default: 'high',
    effective: 'high',
    applies_when_off: false,
    pinned_by_extra_body: false,
    extra_body_effort: null,
    reasoning_off: false,
    ...changes,
  };
}

function Harness({
  initial = null,
  modelOptions = options(),
  onOpen,
  onChoose,
}: {
  initial?: ReasoningEffortChoice;
  modelOptions?: ReasoningEffortOptions | null;
  onOpen?: () => void;
  onChoose?: (choice: ReasoningEffortChoice) => void;
}) {
  const [choice, setChoice] = useState<ReasoningEffortChoice>(initial);
  return (
    <ReasoningEffortPicker
      options={modelOptions}
      choice={choice}
      onOpen={onOpen}
      onChoose={(next) => { setChoice(next); onChoose?.(next); }}
    />
  );
}

const FOLLOW = 'reasoningPicker.chipTitleFollow[reasoningPicker.levels.high]';

describe('ReasoningEffortPicker', () => {
  it('shows nothing for a model that takes no level', () => {
    const { container } = render(<Harness modelOptions={null} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('shows the level the model uses and lets the session pick another', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    const onChoose = vi.fn();
    render(<Harness onOpen={onOpen} onChoose={onChoose} />);

    const chip = screen.getByRole('button', { name: FOLLOW });
    expect(chip).toHaveTextContent('reasoningPicker.chip[reasoningPicker.levels.high]');
    await user.click(chip);
    expect(onOpen).toHaveBeenCalledOnce();

    const menu = screen.getByRole('menu', { name: 'reasoningPicker.title' });
    const items = within(menu).getAllByRole('menuitemradio');
    expect(items.map((item) => item.textContent)).toEqual([
      'reasoningPicker.followreasoningPicker.followDescription[reasoningPicker.levels.high]',
      'reasoningPicker.levels.lowreasoningPicker.descriptions.low',
      'reasoningPicker.levels.mediumreasoningPicker.descriptions.medium',
      'reasoningPicker.levels.highreasoningPicker.descriptions.high',
      'reasoningPicker.levels.xhighreasoningPicker.descriptions.xhigh',
    ]);
    expect(items[0]).toHaveAttribute('aria-checked', 'true');

    await user.click(within(menu).getByRole('menuitemradio', { name: /reasoningPicker.levels.xhigh/ }));
    expect(onChoose).toHaveBeenLastCalledWith('xhigh');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    const chosen = screen.getByRole('button', { name: 'reasoningPicker.chipTitle[reasoningPicker.levels.xhigh]' });
    expect(chosen).toHaveTextContent('reasoningPicker.chip[reasoningPicker.levels.xhigh]');

    await user.click(chosen);
    expect(screen.getByRole('menuitemradio', { name: /reasoningPicker.levels.xhigh/ })).toHaveAttribute('aria-checked', 'true');
    await user.click(screen.getByRole('menuitemradio', { name: /reasoningPicker.follow/ }));
    expect(onChoose).toHaveBeenLastCalledWith(null);
    expect(screen.getByRole('button', { name: FOLLOW })).toBeInTheDocument();
  });

  it('shows the model setting for a choice this model lacks', async () => {
    const user = userEvent.setup();
    render(<Harness initial="max" />);
    await user.click(screen.getByRole('button', { name: FOLLOW }));
    expect(screen.getByRole('menuitemradio', { name: /reasoningPicker.follow/ })).toHaveAttribute('aria-checked', 'true');
  });

  it('closes on Escape and on a click elsewhere', async () => {
    const user = userEvent.setup();
    render(<><Harness /><button type="button">elsewhere</button></>);
    await user.click(screen.getByRole('button', { name: FOLLOW }));
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: FOLLOW }));
    await user.click(screen.getByRole('button', { name: 'elsewhere' }));
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('shows a level fixed by extra_body without offering a choice', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<Harness
      initial="low"
      onOpen={onOpen}
      modelOptions={options({ effective: null, pinned_by_extra_body: true, extra_body_effort: 'max' })}
    />);
    const chip = screen.getByRole('button', { name: 'reasoningPicker.pinnedTitle[reasoningPicker.levels.max]' });
    expect(chip).toHaveAttribute('aria-disabled', 'true');
    expect(chip).toHaveTextContent('reasoningPicker.chip[reasoningPicker.levels.max]');
    await user.click(chip);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
    expect(onOpen).not.toHaveBeenCalled();
  });

  it('shows an empty extra_body level as fixed', () => {
    render(<Harness modelOptions={options({ effective: null, pinned_by_extra_body: true, extra_body_effort: null })} />);
    const chip = screen.getByRole('button', { name: 'reasoningPicker.pinnedEmptyTitle' });
    expect(chip).toHaveTextContent('reasoningPicker.chip[reasoningPicker.pinned]');
  });

  it('shows reasoning switched off without offering a choice', async () => {
    const user = userEvent.setup();
    render(<Harness modelOptions={options({ reasoning_off: true })} />);
    const chip = screen.getByRole('button', { name: 'reasoningPicker.offTitle' });
    expect(chip).toHaveAttribute('aria-disabled', 'true');
    expect(chip).toHaveTextContent('reasoningPicker.chip[reasoningPicker.off]');
    await user.click(chip);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it('still offers levels to a model that sends them with reasoning off', async () => {
    const user = userEvent.setup();
    render(<Harness modelOptions={options({ levels: ['low', 'high', 'max'], reasoning_off: true, applies_when_off: true })} />);
    await user.click(screen.getByRole('button', { name: FOLLOW }));
    const menu = screen.getByRole('menu', { name: 'reasoningPicker.title' });
    expect(within(menu).getByText('reasoningPicker.offStillApplies')).toBeInTheDocument();
    expect(within(menu).getAllByRole('menuitemradio')).toHaveLength(4);
  });

  it('shows a failed read instead of hiding, and reads the levels again when clicked', async () => {
    const user = userEvent.setup();
    const onOpen = vi.fn();
    render(<ReasoningEffortPicker options={null} status="failed" choice="high" onChoose={vi.fn()} onOpen={onOpen} />);
    const chip = screen.getByRole('button', { name: 'reasoningPicker.failedTitle' });
    expect(chip).toHaveTextContent('reasoningPicker.chip[reasoningPicker.failed]');
    await user.click(chip);
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });

  it.each(['idle', 'loading', 'unsupported'] as const)('shows nothing while the read is %s', (status) => {
    const { container } = render(
      <ReasoningEffortPicker options={null} status={status} choice="high" onChoose={vi.fn()} />,
    );
    expect(container).toBeEmptyDOMElement();
  });
});
