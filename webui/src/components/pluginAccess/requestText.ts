import type { TFunction } from 'i18next';

import type { AccessRequest } from '@/api/pluginAccess';
import { formatRelativeTime, formatSmartTime } from '@/utils/time';
import { TONE } from './AccessBadges';

/**
 * How the v0.5 prototype names a request in the approvals list and the bell:
 * 使用权申请 / 全员共享审批 / 所有权转移, and a transfer's states read as a hand-over
 * (待接收 / 已完成交接 / 已拒绝) where a request's read as a decision (待审批 / 已通过 / 已驳回).
 */

/** A share that opens the plugin to everyone (or every member); one to a group or a colleague waits only for code. */
export function opensToEveryone(request: AccessRequest): boolean {
  return request.proposed_grants.some((grant) => grant.level !== 'deny'
    && (grant.subject.kind === 'all' || (grant.subject.kind === 'role' && grant.subject.id === 'member')));
}

export function requestKindLabel(t: TFunction, request: AccessRequest): string {
  if (request.kind === 'share') return t(opensToEveryone(request) ? 'requests.kind.shareAll' : 'requests.kind.share');
  return t(`requests.kind.${request.kind}`);
}

export const REQUEST_KIND_TONE: Record<AccessRequest['kind'], string> = {
  use: TONE.amber,
  share: TONE.role,
  transfer: TONE.personal,
};

export function requestStatusLabel(t: TFunction, request: AccessRequest): string {
  return t(`requests.${request.kind === 'transfer' ? 'transferStatus' : 'status'}.${request.status}`);
}

export const REQUEST_STATUS_TONE: Record<AccessRequest['status'], string> = {
  pending: TONE.amber,
  approved: TONE.green,
  rejected: TONE.neutral,
  invalid: TONE.neutral,
  cancelled: TONE.neutral,
};

const DAY_MS = 24 * 60 * 60 * 1000;

/** As in the prototype: 10 分钟前 within a day, the date after that. */
export function requestTime(createdAt: number, locale: string, now = Date.now()): string {
  return now - createdAt < DAY_MS ? formatRelativeTime(createdAt, locale, now) : formatSmartTime(createdAt, locale, now);
}
