import { useCallback, useContext, useEffect, useRef, useState } from 'react';

import { modelSettingsAPI } from '@/api/provider';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import type { ReasoningEffortOptions } from '@/types';

interface Loaded {
  key: string;
  options: ReasoningEffortOptions | null;
}

/**
 * The reasoning-effort choice a model offers (its levels, the level its
 * requests use now, and whether a level can change them), as the model
 * settings page describes it. `options` is null while loading, for no model,
 * when the model takes no level and when the read fails; `refresh` reads it
 * again (the model's settings may have changed since). A page kept alive in a
 * hidden tab reads it again when it comes back on screen: the model list,
 * where the settings change, is another tab.
 */
export function useModelReasoningEffort(
  model: { providerID: string; modelID: string } | null | undefined,
) {
  const providerID = model?.providerID ?? null;
  const modelID = model?.modelID ?? null;
  const key = providerID && modelID ? `${providerID}/${modelID}` : null;
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!providerID || !modelID || !key) return;
    let cancelled = false;
    modelSettingsAPI.get(providerID, modelID, { reasoning: true })
      .then((response) => {
        if (!cancelled) setLoaded({ key, options: response.data?.reasoning_effort_options ?? null });
      })
      .catch(() => {
        // The composer offers no choice it cannot describe.
        if (!cancelled) setLoaded({ key, options: null });
      });
    return () => { cancelled = true; };
  }, [key, modelID, providerID, revision]);

  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  const paneActive = useContext(PaneActiveContext);
  const wasPaneActive = useRef(paneActive);
  useEffect(() => {
    if (paneActive && !wasPaneActive.current) refresh();
    wasPaneActive.current = paneActive;
  }, [paneActive, refresh]);

  return {
    options: key && loaded?.key === key ? loaded.options : null,
    refresh,
  };
}
