import type { TFunction } from 'i18next';

import { pluginAccessAPI, type AccessRequest } from '@/api/pluginAccess';
import type { useToast } from '@/components/common/Toast';
import { notifyPluginAccessChanged } from '@/hooks/usePluginAccessStatus';
import { extractErrorMessage } from '@/utils/error';

/**
 * 通过 / 驳回 a request, 确认接收 / 拒绝 a transfer — from the approvals list or
 * the bell, the same way: a toast says what happened, and every user of the
 * access status (the bell's count, the menu's count, the lists) reloads.
 * Resolves whether the server took the decision.
 */
export async function decideRequest(
  t: TFunction,
  toast: ReturnType<typeof useToast>,
  request: AccessRequest,
  approve: boolean,
): Promise<boolean> {
  const transfer = request.kind === 'transfer';
  try {
    if (approve) {
      const res = await pluginAccessAPI.approve(request.id);
      // The rules changed after the request (or a deny still applies): nothing was granted.
      if (res.data?.status === 'invalid') toast.warning(t('requests.done.invalid'), res.data.decision_note || undefined);
      else toast.success(t(transfer ? 'requests.done.accept' : 'requests.done.approve'));
    } else {
      await pluginAccessAPI.reject(request.id);
      toast.success(t(transfer ? 'requests.done.refuse' : 'requests.done.reject'));
    }
    notifyPluginAccessChanged();
    return true;
  } catch (err) {
    toast.error(t('requests.failed'), extractErrorMessage(err));
    notifyPluginAccessChanged();
    return false;
  }
}
