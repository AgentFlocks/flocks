import type { TFunction } from 'i18next';
import { describe, expect, it } from 'vitest';

import type { WorkflowJSON } from '@/api/workflow';
import { flowNodeDeps, flowNodeNotes } from './flowDeps';

const t = ((key: string, opts?: Record<string, unknown>) => (opts?.level ? `${key}[${String(opts.level)}]` : key)) as unknown as TFunction;

const workflow = {
  start: 'a',
  nodes: [
    { id: 'a', type: 'tool', tool_name: ' ti_query ' },
    { id: 'b', type: 'subworkflow', workflow_id: 'enrich' },
    { id: 'c', type: 'python', code: "x = tool.run_safe('edr_device', ip=ip)\ny = tool.run( \"ti_query\" )\nz = tool.run_safe('edr_device')" },
    { id: 'd', type: 'python', code: 'for name in NAMES:\n    tool.run_safe(name)' },
    { id: 'e', type: 'llm', prompt: 'Summarise' },
    // A tool node's name is what it calls; code that only mentions a tool is not a call.
    { id: 'f', type: 'logic', description: 'route', code: 'note = "tool.run is not called here"' },
  ],
  edges: [],
} as unknown as WorkflowJSON;

describe('flow node dependencies (the v0.5 prototype\'s flow marks)', () => {
  it('reads tool and subworkflow nodes and the tools python calls by name, once each', () => {
    const deps = flowNodeDeps(workflow);
    expect(deps.a).toEqual({ deps: [{ type: 'tool', id: 'ti_query' }], dynamic: false });
    expect(deps.b).toEqual({ deps: [{ type: 'workflow', id: 'enrich' }], dynamic: false });
    expect(deps.c.deps).toEqual([{ type: 'tool', id: 'edr_device' }, { type: 'tool', id: 'ti_query' }]);
    expect(deps.d).toEqual({ deps: [], dynamic: true });
    expect(deps.e).toEqual({ deps: [], dynamic: false });
    expect(deps.f).toEqual({ deps: [], dynamic: false });
  });

  it('names the lowest level among what a node calls, and warns below 可使用', () => {
    const notes = flowNodeNotes(t, flowNodeDeps(workflow), {
      'tool:ti_query': 'edit',
      'tool:edr_device': 'use',
      'workflow:enrich': 'view',
    });
    expect(notes.a).toEqual({ tone: 'ok', text: 'drawer.flowNode.granted[level.edit]' });
    expect(notes.b).toEqual({ tone: 'warn', text: 'drawer.flowNode.missing[level.view]' });
    expect(notes.c).toEqual({ tone: 'ok', text: 'drawer.flowNode.granted[level.use]' });
    expect(notes.d).toEqual({ tone: 'muted', text: 'drawer.flowNode.dynamic' });
    expect(notes.e).toEqual({ tone: 'muted', text: 'drawer.flowNode.builtin' });
  });

  it('calls a plugin the viewer may not see 不可见', () => {
    const notes = flowNodeNotes(t, flowNodeDeps(workflow), { 'tool:edr_device': 'use' });
    expect(notes.a).toEqual({ tone: 'warn', text: 'drawer.flowNode.missing[level.deny]' });
    expect(notes.c).toEqual({ tone: 'warn', text: 'drawer.flowNode.missing[level.deny]' });
  });
});
