import { sceneSuitesAPI } from '@/api/sceneSuites';
import { notifySceneSuitesChanged } from '@/hooks/useSceneSuiteUpdates';

/**
 * Pin a scene to the top navigation, or take its pin off. The layout reads the
 * pins from the scene list, so the list is read again once the server agrees.
 */
export async function setScenePinned(suiteId: string, pinned: boolean): Promise<void> {
  if (pinned) await sceneSuitesAPI.pin(suiteId);
  else await sceneSuitesAPI.unpin(suiteId);
  await notifySceneSuitesChanged();
}
