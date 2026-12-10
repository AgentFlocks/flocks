import { DEFAULT_UPDATE_CHANNEL, type VersionInfo } from '@/api/update';

export const UPDATE_DISMISSED_KEY = 'flocks-update-dismissed';

/** The new enterprise edition, which this dialog offered a machine with a licence until 2026.12: dismissals of
 * it stay apart from the open edition's. */
export const ENTERPRISE_UPDATE_CHANNEL = 'enterprise';

function normalizeVersionPart(value?: string | null): string {
  const normalized = (value || '').trim();
  return normalized || 'none';
}

/** `<channel>:<latest version>`; the channel keeps dismissals of different update channels apart. */
export function buildUpdateDismissalKey(info?: VersionInfo | null): string | null {
  if (!info) {
    return null;
  }

  const latestVersion = info.latest_version || info.current_version;
  if (!latestVersion) {
    return null;
  }
  return `${info.channel || DEFAULT_UPDATE_CHANNEL}:${normalizeVersionPart(latestVersion)}`;
}

export function isUpdateDismissed(info: VersionInfo | null | undefined, dismissedValue: string | null): boolean {
  if (!dismissedValue) {
    return false;
  }

  const dismissalKey = buildUpdateDismissalKey(info);
  if (dismissalKey && dismissedValue === dismissalKey) {
    return true;
  }
  // Older records carry no channel of this one's and were never about it; a record of this one's
  // is not about another's.
  if (info?.channel === ENTERPRISE_UPDATE_CHANNEL || dismissedValue.startsWith(`${ENTERPRISE_UPDATE_CHANNEL}:`)) {
    return false;
  }

  // Older releases stored either the bare current version or a differently
  // prefixed `<prefix>:<version>` key; keep those dismissals valid for the same version.
  const latestVersion = normalizeVersionPart(info?.latest_version || info?.current_version);
  const separator = dismissedValue.indexOf(':');
  const dismissedVersion = separator === -1 ? dismissedValue : dismissedValue.slice(separator + 1);
  return dismissedVersion === latestVersion || dismissedValue === info?.current_version;
}
