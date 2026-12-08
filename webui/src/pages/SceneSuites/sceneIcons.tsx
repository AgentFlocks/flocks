import type { LucideIcon } from 'lucide-react';
import {
  Activity,
  Bell,
  Bug,
  FileSearch,
  Layers,
  Monitor,
  Network,
  Radar,
  ScanSearch,
  Search,
  Server,
  ShieldAlert,
  ShieldCheck,
  Target,
} from 'lucide-react';
import type { HubSceneSuite } from '@/api/hub';

/** Icons a suite may name in its `scene.icon`; anything else falls back on its parts. */
const ICONS: Record<string, LucideIcon> = {
  Activity,
  Bell,
  BellRing: Bell,
  Bug,
  FileSearch,
  Layers,
  Monitor,
  Network,
  Radar,
  ScanSearch,
  Search,
  Server,
  ShieldAlert,
  ShieldCheck,
  Target,
};

export function sceneIcon(suite: HubSceneSuite): LucideIcon {
  if (suite.icon && ICONS[suite.icon]) return ICONS[suite.icon];
  const id = suite.id.toLowerCase();
  if (id.includes('soc') || id.includes('alert')) return Bell;
  if (id.includes('vuln')) return ShieldCheck;
  if (id.includes('asset')) return Layers;
  if (id.includes('audit') || id.includes('code')) return ScanSearch;
  if (id.includes('device') || id.includes('inspect')) return Monitor;
  if (id.includes('intel') || id.includes('exposure')) return Radar;
  return Layers;
}

export function SceneIcon({ suite, className = 'h-4 w-4' }: { suite: HubSceneSuite; className?: string }) {
  const Icon = sceneIcon(suite);
  return (
    <span className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border border-gray-200 bg-gray-50 text-gray-600">
      <Icon className={className} aria-hidden="true" />
    </span>
  );
}
