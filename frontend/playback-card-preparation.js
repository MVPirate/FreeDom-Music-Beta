/* Owns viewport plans; the shared coordinator owns resolved links. */
function createCardPreparation({ coordinator, isEligible, keyOf, root = null,
  limit = 4, settleMs = 180, knownMany = null, wantBuffer = false }) {
  keyOf ??= coordinator.keyOf;
  limit = Math.max(1, Math.min(8, Math.floor(limit) || 4));
  const rows = new Map();
  const visible = new Set();
  let selected = new Map(), bufferedKey;
  let timer, revision = 0, suspended = false, disposed = false, lookup;
  const observer = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (!rows.has(entry.target)) continue;
      if (entry.isIntersecting && entry.intersectionRatio > 0) visible.add(entry.target);
      else visible.delete(entry.target);
    }
    changed();
  }, { root, threshold: [0, 0.1] });

  function release(track) {
    if (['queued', 'resolving'].includes(coordinator.state(track))) {
      coordinator.cancel(track, { priority: 'visible' });
    }
  }

  async function reconcile(epoch) {
    const next = new Map();
    let target;
    const candidates = [...visible].filter(row => row.isConnected &&
      !row.closest('[hidden], [inert], [aria-hidden="true"]') &&
      row.getClientRects().length && getComputedStyle(row).visibility === 'visible')
      .map(row => ({ row, track: rows.get(row), rect: row.getBoundingClientRect() }))
      .sort((a, b) => a.rect.top - b.rect.top || a.rect.left - b.rect.left);
    for (const { row, track } of candidates) {
      if (!isEligible(track)) continue;
      const key = keyOf(track);
      if (!key || next.has(key)) continue;
      next.set(key, track);
      if (target === undefined && (typeof wantBuffer === 'function' ? wantBuffer(row) : wantBuffer)) {
        target = key;
      }
      if (next.size === limit) break;
    }
    if (bufferedKey !== undefined && bufferedKey !== target) {
      coordinator.releaseVisibleBuffer(selected.get(bufferedKey));
      bufferedKey = undefined;
    }
    for (const [key, track] of selected) {
      if (!next.has(key)) release(track);
    }
    const entering = [...next].filter(([key, track]) => !selected.has(key) ||
      coordinator.state(track) === 'unknown' || (key === target && key !== bufferedKey));
    selected = next;
    if (knownMany && entering.length) {
      lookup = new AbortController();
      try {
        await knownMany(entering.map(([, track]) => track), { signal: lookup.signal });
      } catch {
        // A metadata miss must not block the normal preparation route.
      }
    }
    if (epoch !== revision) return;
    for (const [key, track] of entering) {
      const accepted = coordinator.request(track, { priority: 'visible', wantBuffer: key === target });
      if (accepted && key === target) bufferedKey = key;
    }
  }

  function changed() {
    clearTimeout(timer);
    lookup?.abort();
    const epoch = ++revision;
    if (disposed || suspended || document.hidden) return;
    timer = setTimeout(() => void reconcile(epoch), settleMs);
  }

  const mutations = new MutationObserver(records => {
    let dirty = false;
    for (const record of records) {
      if (record.type === 'attributes') {
        dirty = true;
        continue;
      }
      for (const removed of record.removedNodes) {
        if (removed.nodeType !== 1 || removed.isConnected) continue;
        for (const row of [removed, ...removed.querySelectorAll('[data-catalog-prepare-row]')]) {
          if (!rows.delete(row)) continue;
          observer.unobserve(row);
          visible.delete(row);
          row.removeAttribute('data-catalog-prepare-row');
          dirty = true;
        }
      }
    }
    if (dirty) changed();
  });
  mutations.observe(root || document.body, {
    childList: true, subtree: true, attributes: true,
    attributeFilter: ['hidden', 'inert', 'aria-hidden'],
  });

  function observe(row, track) {
    if (disposed || !isEligible(track)) return;
    rows.set(row, track);
    row.setAttribute('data-catalog-prepare-row', '');
    observer.observe(row);
    changed();
  }

  function releaseViewport() {
    for (const track of selected.values()) release(track);
    if (bufferedKey !== undefined) coordinator.releaseVisibleBuffer(selected.get(bufferedKey));
    bufferedKey = undefined;
    selected.clear();
  }

  function suspend() {
    suspended = true;
    changed();
    releaseViewport();
  }

  function resume() {
    suspended = false;
    changed();
  }

  function visibility() {
    changed();
    if (document.hidden) releaseViewport();
  }

  document.addEventListener('visibilitychange', visibility);
  return { observe, changed, suspend, resume, dispose() {
    disposed = true;
    suspend();
    mutations.disconnect();
    observer.disconnect();
    document.removeEventListener('visibilitychange', visibility);
    for (const row of rows.keys()) row.removeAttribute('data-catalog-prepare-row');
    rows.clear();
    visible.clear();
  } };
}

globalThis.createCardPreparation = createCardPreparation;
