/* Wave adapter for the shared preparation coordinator. */
window.PlaybackWavePreparation = (() => {
  function createWavePreparation({ coordinator, fetchSelection, candidates = 10, links = 3,
    canBuffer = () => false }) {
    let owned = [];
    let current;
    function cancel({ pendingOnly = false } = {}) {
      current?.abort();
      current = undefined;
      for (const track of owned) {
        if (!pendingOnly || ['queued', 'resolving'].includes(coordinator.state(track))) {
          coordinator.cancel(track, { priority: 'wave' });
        }
      }
      owned = [];
    }
    async function prime(tracks, { signal } = {}) {
      cancel();
      const controller = current = new AbortController();
      const abort = () => { if (current === controller) cancel(); };
      if (signal?.aborted) {
        abort();
        return [];
      }
      signal?.addEventListener('abort', abort, { once: true });
      try {
        const selection = tracks ?? (await fetchSelection({ signal: controller.signal, limit: candidates })).tracks;
        if (controller.signal.aborted) return [];
        for (const track of selection.slice(0, candidates)) {
          if (owned.length >= links) break;
          if (!track.is_trailer && coordinator.request(track, {
            priority: 'wave', wantBuffer: owned.length === 0 && canBuffer(),
          })) owned.push(track);
        }
        return selection;
      } finally {
        signal?.removeEventListener('abort', abort);
      }
    }
    return { prime, cancel, dispose: cancel };
  }
  return { createWavePreparation };
})();
