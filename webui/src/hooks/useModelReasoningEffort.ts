import { useCallback, useContext, useEffect, useRef, useState } from 'react';

import { modelSettingsAPI } from '@/api/provider';
import { PaneActiveContext } from '@/components/layout/PaneActiveContext';
import type { ReasoningEffortOptions } from '@/types';

/**
 * Where the read of a model's reasoning-effort choice stands: `idle` (no
 * model), `loading`, `ready` (the model offers levels), `unsupported` (it
 * takes none) or `failed` (the read failed).
 */
export type ReasoningEffortReadStatus = 'idle' | 'loading' | 'ready' | 'unsupported' | 'failed';

/** A finished read of a model's reasoning-effort choice. */
export interface ReasoningEffortRead {
  status: 'ready' | 'unsupported' | 'failed';
  options: ReasoningEffortOptions | null;
}

interface Loaded extends ReasoningEffortRead {
  key: string;
}

interface PendingRead {
  key: string;
  revision: number;
  promise: Promise<Loaded>;
}

/**
 * The reasoning-effort choice a model offers (its levels, the level its
 * requests use now, and whether a level can change them), as the model
 * settings page describes it. `options` is null unless `status` is `ready`;
 * `refresh` reads it again (the model's settings may have changed since). A
 * page kept alive in a hidden tab reads it again when it comes back on screen:
 * the model list, where the settings change, is another tab.
 *
 * `settle` gives the read of the model shown now once it has finished, so a
 * prompt sent while the levels are still loading (just after a page refresh or
 * a model switch) can wait for them instead of dropping the session's level.
 */
export function useModelReasoningEffort(
  model: { providerID: string; modelID: string } | null | undefined,
) {
  const providerID = model?.providerID ?? null;
  const modelID = model?.modelID ?? null;
  const key = providerID && modelID ? `${providerID}/${modelID}` : null;
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [revision, setRevision] = useState(0);
  const readRef = useRef<PendingRead | null>(null);
  // The model and read this render shows, for a send that settles them later.
  const latestRef = useRef({ providerID, modelID, revision, loaded });
  latestRef.current = { providerID, modelID, revision, loaded };

  /** The model's read at this revision; started on first use, shared afterwards. */
  const read = useCallback((provider: string, modelName: string, at: number): PendingRead => {
    const readKey = `${provider}/${modelName}`;
    const current = readRef.current;
    if (current?.key === readKey && current.revision === at) return current;
    const promise = modelSettingsAPI.get(provider, modelName, { reasoning: true })
      .then((response): Loaded => {
        const options = response.data?.reasoning_effort_options ?? null;
        return { key: readKey, options, status: options ? 'ready' : 'unsupported' };
      })
      // The composer offers no choice it cannot describe.
      .catch((): Loaded => ({ key: readKey, options: null, status: 'failed' }));
    readRef.current = { key: readKey, revision: at, promise };
    return readRef.current;
  }, []);

  useEffect(() => {
    if (!providerID || !modelID) return;
    let cancelled = false;
    void read(providerID, modelID, revision).promise.then((result) => {
      if (!cancelled) setLoaded(result);
    });
    return () => { cancelled = true; };
  }, [modelID, providerID, read, revision]);

  const refresh = useCallback(() => setRevision((value) => value + 1), []);

  /**
   * The finished read of a model (by default the one shown now; null for no
   * model): at once when it has one, else when the read in flight, or a retry
   * of a failed one, ends. A send started before the page switched models
   * passes the model it was sent with. A refresh of a model already read does
   * not hold anything up.
   */
  const settle = useCallback(async (
    target?: { providerID: string; modelID: string } | null,
  ): Promise<ReasoningEffortRead | null> => {
    const latest = latestRef.current;
    const provider = target ? target.providerID : latest.providerID;
    const modelName = target ? target.modelID : latest.modelID;
    if (!provider || !modelName) return null;
    const known = latest.loaded?.key === `${provider}/${modelName}` ? latest.loaded : null;
    if (known && known.status !== 'failed') return known;
    return read(provider, modelName, latest.revision).promise;
  }, [read]);

  const paneActive = useContext(PaneActiveContext);
  const wasPaneActive = useRef(paneActive);
  useEffect(() => {
    if (paneActive && !wasPaneActive.current) refresh();
    wasPaneActive.current = paneActive;
  }, [paneActive, refresh]);

  const shown = key && loaded?.key === key ? loaded : null;
  const status: ReasoningEffortReadStatus = !key ? 'idle' : shown ? shown.status : 'loading';
  return {
    options: shown?.options ?? null,
    status,
    refresh,
    settle,
  };
}
