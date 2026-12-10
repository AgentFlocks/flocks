import type { TFunction } from 'i18next';

import type { AccessLevel } from '@/api/pluginAccess';
import type { WorkflowJSON } from '@/api/workflow';
import type { FlowNodeNote } from '@/pages/WorkflowDetail/FlowCanvas';
import { levelLabel } from './AccessBadges';

/** A plugin a workflow node calls. */
export interface FlowDep {
  type: 'tool' | 'workflow';
  id: string;
}

export interface FlowNodeDeps {
  deps: FlowDep[];
  /** Python that calls tools by a name it works out as it runs: each call is checked then. */
  dynamic: boolean;
}

// tool.run("name", ...) / tool.run_safe('name', ...): the calls a python node names outright.
const LITERAL_TOOL_CALL = /\btool\.run(?:_safe)?\(\s*(['"])([^'"\s]+)\1/g;
const ANY_TOOL_CALL = /\btool\.run(?:_safe)?\(/;

const RANK: Record<AccessLevel, number> = { none: 0, view: 1, use: 2, edit: 3 };

/** What each node of *workflow* calls, as far as the workflow itself says. */
export function flowNodeDeps(workflow: WorkflowJSON): Record<string, FlowNodeDeps> {
  const out: Record<string, FlowNodeDeps> = {};
  for (const node of workflow.nodes) {
    const deps: FlowDep[] = [];
    const toolName = node.type === 'tool' ? node.tool_name?.trim() : '';
    if (toolName) deps.push({ type: 'tool', id: toolName });
    const workflowId = node.type === 'subworkflow' ? node.workflow_id?.trim() : '';
    if (workflowId) deps.push({ type: 'workflow', id: workflowId });
    const code = node.code ?? '';
    for (const match of code.matchAll(LITERAL_TOOL_CALL)) deps.push({ type: 'tool', id: match[2] });
    const unique = deps.filter((dep, index) => deps.findIndex((other) => other.type === dep.type && other.id === dep.id) === index);
    out[node.id] = { deps: unique, dynamic: unique.length === 0 && ANY_TOOL_CALL.test(code) };
  }
  return out;
}

/**
 * The v0.5 prototype's node status: 已获权限 · the lowest level among what it
 * calls, 依赖未获使用权 when that is below 可使用, 内置节点 when it calls nothing.
 * *levels* is the viewer's level by ``type:id``; a plugin missing from it is one
 * they may not see.
 */
export function flowNodeNotes(
  t: TFunction,
  nodes: Record<string, FlowNodeDeps>,
  levels: Record<string, AccessLevel>,
): Record<string, FlowNodeNote> {
  const notes: Record<string, FlowNodeNote> = {};
  for (const [nodeId, { deps, dynamic }] of Object.entries(nodes)) {
    if (deps.length === 0) {
      notes[nodeId] = { tone: 'muted', text: t(dynamic ? 'drawer.flowNode.dynamic' : 'drawer.flowNode.builtin') };
      continue;
    }
    const lowest = deps
      .map((dep) => levels[`${dep.type}:${dep.id}`] ?? 'none')
      .reduce((a, b) => (RANK[b] < RANK[a] ? b : a));
    const level = lowest === 'none' ? t('level.deny') : levelLabel(t, lowest);
    notes[nodeId] = RANK[lowest] >= RANK.use
      ? { tone: 'ok', text: t('drawer.flowNode.granted', { level }) }
      : { tone: 'warn', text: t('drawer.flowNode.missing', { level }) };
  }
  return notes;
}
