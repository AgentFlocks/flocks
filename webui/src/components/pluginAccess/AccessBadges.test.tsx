import { render, screen } from '@testing-library/react';
import type { TFunction } from 'i18next';
import { describe, expect, it } from 'vitest';

import { LevelBadge, MyAccess, OwnershipBadge, ScopeSummary } from './AccessBadges';

const t = ((key: string, opts?: Record<string, unknown>) => (opts?.name ? `${key}:${String(opts.name)}` : key)) as unknown as TFunction;

describe('plugin access badges (v0.5 prototype colours)', () => {
  it('colours a grant by who it is for: roles indigo, groups teal, colleagues violet, 不可见 red', () => {
    render(
      <ScopeSummary
        t={t}
        scope={[
          { kind: 'all', id: '', label: '全员', level: 'use' },
          { kind: 'role', id: 'member', label: '普通成员角色', level: 'view' },
          { kind: 'group', id: 'g1', label: 'SOC', level: 'view' },
          { kind: 'user', id: 'u1', label: 'Bo', level: 'edit' },
          { kind: 'group', id: 'g2', label: 'Red team', level: 'deny' },
        ]}
      />,
    );
    // formatGrantBadge's short names: 全员, 角色: 普通成员, the group's or colleague's name.
    expect(screen.getByText('roles.short.all').parentElement).toHaveClass('bg-indigo-50');
    expect(screen.getByText('roles.short.member').parentElement).toHaveClass('bg-indigo-50');
    expect(screen.getByText('SOC').parentElement).toHaveClass('bg-teal-50');
    expect(screen.getByText('Bo').parentElement).toHaveClass('bg-violet-50');
    expect(screen.getByText('Red team').parentElement).toHaveClass('bg-red-50');
    expect(screen.getByText('Red team').parentElement).toHaveTextContent('Red team· level.deny');
    expect(screen.getByText('roles.short.all').parentElement).toHaveTextContent('roles.short.all· level.use');
  });

  it('shows a grant to a disabled group in grey, named as stopped, without a level', () => {
    render(<ScopeSummary t={t} scope={[{ kind: 'group', id: 'g1', label: 'SOC', level: 'use', inactive: true }]} />);
    const badge = screen.getByText('scope.disabled:SOC').parentElement as HTMLElement;
    expect(badge).toHaveClass('bg-gray-100');
    expect(badge).not.toHaveTextContent('level.use');
  });

  it('says 暂未开放 when the plugin is opened to nobody', () => {
    render(<ScopeSummary t={t} scope={[]} />);
    expect(screen.getByText('scope.notOpened')).toHaveClass('bg-gray-100');
  });

  it('marks levels and ownership the prototype way, and a member\'s own access with its source', () => {
    render(
      <>
        <LevelBadge t={t} level="edit" />
        <LevelBadge t={t} level="use" />
        <LevelBadge t={t} level="view" />
        <OwnershipBadge t={t} summary={{ ownership: 'personal', ownerName: 'Bo', isOwner: false }} />
        <OwnershipBadge t={t} summary={{ ownership: 'official', ownerName: null, isOwner: false }} />
        <MyAccess t={t} summary={{ level: 'view', source: '已开放给其他成员，可申请使用' }} />
      </>,
    );
    expect(screen.getByText('level.edit')).toHaveClass('bg-violet-50');
    expect(screen.getByText('level.use')).toHaveClass('bg-green-50');
    expect(screen.getAllByText('level.view')[0]).toHaveClass('bg-amber-50');
    expect(screen.getByText('ownership.personal · Bo').parentElement).toHaveClass('bg-violet-50');
    expect(screen.getByText('ownership.official')).toHaveClass('bg-gray-100');
    expect(screen.getByText('已开放给其他成员，可申请使用')).toHaveClass('text-slate-500');
  });
});
