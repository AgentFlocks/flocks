import { describe, expect, it } from 'vitest';
import type { HubSceneSuite } from '@/api/hub';
import { cardIcons, filterScenes, primaryAction, socCategories, sortScenes, statusBadges, DEFAULT_FILTERS } from './model';

function suite(id: string, overrides: Partial<HubSceneSuite> = {}): HubSceneSuite {
  return {
    id, name: id, description: '', version: '1.0.0', edition: 'oss', state: 'available',
    origin: 'builtin', installed: false, packageOrder: 0, ...overrides,
  };
}

const NO_GROUPS = { groups: [], members: {} };

describe('scene manager model', () => {
  it('orders built-in scenes by package order and custom ones by install time, uninstalled last', () => {
    const scenes = [
      suite('c-none', { origin: 'custom' }),
      suite('b2', { packageOrder: 2 }),
      suite('c-old', { origin: 'custom', installed: true, state: 'installed', installedAt: 10 }),
      suite('b1', { packageOrder: 1 }),
      suite('c-new', { origin: 'custom', installed: true, state: 'installed', installedAt: 20 }),
    ];
    expect(sortScenes(scenes).map((item) => item.id)).toEqual(['b1', 'b2', 'c-new', 'c-old', 'c-none']);
  });

  it('keeps a scene still to launch out of 未安装 and out of the switch filters', () => {
    const scenes = [
      suite('open'),
      suite('soon', { availability: 'comingSoon' }),
      suite('on', { installed: true, state: 'installed', enabled: true }),
      suite('off', { installed: true, state: 'installed', enabled: false }),
    ];
    expect(filterScenes(scenes, { ...DEFAULT_FILTERS, install: ['notInstalled'] }, NO_GROUPS).map((item) => item.id)).toEqual(['open']);
    expect(filterScenes(scenes, { ...DEFAULT_FILTERS, enable: ['enabled', 'disabled'] }, NO_GROUPS).map((item) => item.id)).toEqual(['on', 'off']);
    expect(filterScenes(scenes, { ...DEFAULT_FILTERS, install: ['installed'], enable: ['disabled'] }, NO_GROUPS).map((item) => item.id)).toEqual(['off']);
  });

  it('filters by group membership, ungrouped including members of deleted groups', () => {
    const scenes = [suite('a'), suite('b'), suite('c')];
    const groups = { groups: [{ id: 'g1', name: 'G' }], members: { a: 'g1', b: 'gone' } };
    expect(filterScenes(scenes, { ...DEFAULT_FILTERS, group: 'g1' }, groups).map((item) => item.id)).toEqual(['a']);
    expect(filterScenes(scenes, { ...DEFAULT_FILTERS, group: 'ungrouped' }, groups).map((item) => item.id)).toEqual(['b', 'c']);
  });

  it('picks badges and actions by state', () => {
    const needsConfig = suite('x', { installed: true, state: 'updateAvailable', enabled: true, configured: false, configState: 'failed' });
    expect(statusBadges(needsConfig, null).map((badge) => badge.key)).toEqual(['enabled', 'checkFailed', 'updatable']);
    expect(primaryAction(needsConfig, null)).toBe('configure');
    expect(cardIcons(needsConfig, null)).toEqual({ uninstall: true, remove: false, group: true, edit: false });
    // 删除 is for a custom scene its extension can delete, once it is not installed.
    const deletable = suite('c', { origin: 'custom', deletable: true });
    expect(cardIcons(deletable, null)).toEqual({ uninstall: false, remove: true, group: true, edit: false });
    expect(cardIcons({ ...deletable, installed: true, state: 'installed', configured: true }, null).remove).toBe(false);
    expect(cardIcons({ ...deletable, locked: true }, null).remove).toBe(false);
    expect(cardIcons(suite('b', { deletable: true }), null).remove).toBe(false);
    expect(cardIcons(suite('n', { origin: 'custom' }), null).remove).toBe(false);
    expect(primaryAction(suite('y', { locked: true, lockReason: 'edition' }), null)).toBe('applyPro');
    expect(primaryAction(suite('z'), { suiteId: 'z', kind: 'install', status: 'running' })).toBe('viewProgress');
    expect(statusBadges(suite('s', { availability: 'comingSoon' }), null).map((badge) => badge.key)).toEqual(['comingSoon']);
  });

  it('files the SOC menu by category, uncategorized last, hiding off and locked scenes', () => {
    const scenes = [
      suite('a', { installed: true, state: 'installed', enabled: true, category: '未分类' }),
      suite('b', { installed: true, state: 'installed', enabled: true, category: '安全运营', packageOrder: 2 }),
      suite('c', { installed: true, state: 'installed', enabled: false, category: '安全运营' }),
      suite('d', { installed: true, state: 'installed', enabled: true, category: '安全运营', packageOrder: 1 }),
      suite('e', { installed: true, state: 'installed', enabled: true, locked: true, category: '风险与漏洞' }),
      suite('f', { category: '风险与漏洞' }),
    ];
    expect(socCategories(scenes, '未分类').map(({ name, suites }) => [name, suites.map((item) => item.id)])).toEqual([
      ['安全运营', ['d', 'b']],
      ['未分类', ['a']],
    ]);
  });
});
