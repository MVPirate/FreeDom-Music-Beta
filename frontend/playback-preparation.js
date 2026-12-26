/* Loaded before the player. The coordinator owns only in-memory preparation resources. */
globalThis.PlaybackPreparation = (() => {
  const priorities = Object.freeze({ page: 0, wave: 1, visible: 2, following: 3, next: 4 });
  const numericId = value => /^[1-9]\d*$/.test(String(value)) ? String(value) : null;

  function identify(track) {
    if (!track || track.is_trailer) return null;
    const external = Boolean(track.playback_ticket);
    const local = !external && numericId(track.id);
    const source = track.source_id;
    const yandex = numericId(track.yandex_track_id || (track.provider === 'yandex' && source));
    const hitmo = track.provider === 'hitmo' && numericId(String(source).replace(/^hitmo:\/song\//, ''));
    const soundcloud = track.provider === 'soundcloud' && (numericId(source) ||
      (typeof source === 'string' && /^sc:[^/]+\/[^/]+$/i.test(source) && source.toLowerCase()));
    const playback = typeof track.playback_id === 'string' && track.playback_id;
    const aliases = [
      yandex && 'yandex:' + yandex, soundcloud && 'soundcloud:' + soundcloud,
      hitmo && 'hitmo:' + hitmo, playback && 'playback:' + playback, local && 'local:' + local,
    ].filter(Boolean);
    const recordingKey = aliases[0];
    // Transport keys never coalesce local files with external attempts.
    const providerKey = track.provider === 'yandex' && yandex ? 'yandex:' + yandex :
      soundcloud ? 'soundcloud:' + soundcloud : hitmo ? 'hitmo:' + hitmo : null;
    const delivery = external ? (playback ? 'playback:' + playback : providerKey) : local && 'local:' + local;
    if (!recordingKey || !delivery) return null;
    return { recordingKey, aliases, deliveryKey: delivery, kind: external ? 'external' : 'local' };
  }

  function enrolled(track, config) {
    const identity = identify(track);
    if (!identity) return false;
    if (config?.mode === 'all') return true;
    if (config?.mode !== 'selected') return false;
    return identity.aliases.some(key => config.recording_keys?.includes(key)) ||
      track.artists?.some(artist => (artist.source || track.provider) === 'yandex' &&
        config.yandex_artist_ids?.includes(numericId(artist.id))) === true;
  }

  function create({ resolve, compatibility = () => '', buffer = null, onState = () => {},
    capacity = 8, timeoutMs = 12000, now = Date.now, retainQueueBuffers = false }) {
    const entries = new Map();
    let active, foreground;
    const standbys = new Map();
    const keyOf = track => {
      const identity = identify(track);
      return identity && JSON.stringify([identity.deliveryKey, compatibility(track)]);
    };
    function transition(entry, state) {
      entry.state = state;
      onState({ state, priority: entry.priority, kind: entry.kind });
    }
    function dropStandby(entry) {
      const slot = standbys.get(entry);
      if (!slot) return;
      standbys.delete(entry);
      slot.dispose();
      if (entries.get(entry.key) === entry) transition(entry, 'url_ready');
    }
    function remove(entry, state) {
      entries.delete(entry.key);
      clearTimeout(entry.expiration);
      dropStandby(entry);
      entry.controller.abort();
      transition(entry, state);
    }
    function ready(entry) {
      if (!entry?.result) return false;
      if (entry.expiresAt > now()) return true;
      remove(entry, 'expired');
      return false;
    }
    function startBuffer(entry) {
      if (!buffer || !entry.wantBuffer || !(entry.result.url || entry.result.preview?.url) || foreground) return;
      if (standbys.has(entry)) return;
      const limit = entry.priority >= priorities.following ? 2 : 1;
      if (standbys.size >= limit) {
        const victim = [...standbys.keys()].sort((a, b) => a.priority - b.priority)[0];
        if (victim.priority > entry.priority) return;
        dropStandby(victim);
      }
      const resource = buffer(entry.track, entry.result);
      if (!resource) return;
      standbys.set(entry, resource);
      transition(entry, 'buffering');
      Promise.resolve(resource.ready).then(() => {
        if (standbys.get(entry) === resource && ready(entry)) transition(entry, 'buffer_ready');
      }, () => {
        if (standbys.get(entry) === resource) dropStandby(entry);
      });
    }
    function pump() {
      if (active || foreground) return;
      const entry = [...entries.values()].filter(item => item.state === 'queued')
        .sort((a, b) => b.priority - a.priority)[0];
      if (!entry) return;
      active = entry;
      transition(entry, 'resolving');
      const timeout = setTimeout(() => {
        if (entries.get(entry.key) === entry) remove(entry, 'failed');
      }, timeoutMs);
      void Promise.resolve().then(() => entry.controller.signal.aborted ? null :
        resolve(entry.track, { signal: entry.controller.signal, priority: entry.priority, purpose: entry.purpose }))
        .then(prepared => {
          if (entries.get(entry.key) !== entry) return;
          if (!(prepared?.result?.url || prepared?.result?.generation) ||
              !Number.isFinite(prepared.expiresAt) || prepared.expiresAt <= now()) {
            remove(entry, 'failed');
            return;
          }
          Object.assign(entry, prepared);
          entry.expiration = setTimeout(() => remove(entry, 'expired'), entry.expiresAt - now());
          transition(entry, 'url_ready');
          startBuffer(entry);
        }).catch(() => {
          if (entries.get(entry.key) === entry) remove(entry, 'failed');
        }).finally(() => {
          clearTimeout(timeout);
          active = null;
          pump();
        });
    }
    function request(track, { priority = 'visible', wantBuffer = false } = {}) {
      const identity = identify(track);
      const key = keyOf(track);
      if (!key || !Object.hasOwn(priorities, priority) || foreground && priority === 'visible') return false;
      const rank = priorities[priority];
      let entry = entries.get(key);
      if (entry?.result && !ready(entry)) entry = null;
      if (entry) {
        if (rank > entry.priority) entry.purpose = priority;
        entry.priority = Math.max(entry.priority, rank);
        entry.wantBuffer ||= wantBuffer;
        if (entry.result) startBuffer(entry);
        return true;
      }
      if (entries.size >= capacity) {
        const victim = [...entries.values()].filter(item => item !== active &&
            (item.priority < rank || item.priority === rank && item.result))
          .sort((a, b) => a.priority - b.priority)[0];
        if (!victim) return false;
        remove(victim, 'cancelled');
      }
      entry = { key, track, kind: identity.kind, priority: rank, purpose: priority, wantBuffer, controller: new AbortController() };
      entries.set(key, entry);
      transition(entry, 'queued');
      if (rank >= priorities.following && active?.state === 'resolving' && active.priority < priorities.following) {
        remove(active, 'cancelled');
      }
      pump();
      return true;
    }
    function cancel(track, { priority } = {}) {
      const entry = entries.get(keyOf(track));
      if (entry && (priority === undefined || entry.priority === priorities[priority])) remove(entry, 'cancelled');
    }
    function state(track) {
      const entry = entries.get(keyOf(track));
      return entry?.result && !ready(entry) ? 'expired' : entry?.state || 'unknown';
    }
    function take(track) {
      const entry = entries.get(keyOf(track));
      if (!ready(entry)) return null;
      const result = entry.result;
      const standby = standbys.get(entry);
      const audio = entry.state === 'buffer_ready' ? standby?.audio : null;
      if (audio) {
        standby.detach();
        standbys.delete(entry);
        transition(entry, 'url_ready');
      }
      if (result.confirmation) entry.result = { ...result, confirmation: undefined };
      return { result, audio };
    }
    function beginPlay(keepTrack) {
      const token = foreground = Symbol();
      for (const entry of entries.values()) {
        if (entry.state === 'resolving' || entry.state === 'queued' && entry.priority === priorities.visible) {
          remove(entry, 'cancelled');
        }
      }
      const keepKey = keepTrack && keyOf(keepTrack);
      for (const entry of standbys.keys()) {
        if (entry.key !== keepKey && !(retainQueueBuffers && entry.priority >= priorities.following)) {
          dropStandby(entry);
        }
      }
      return () => {
        if (foreground !== token) return;
        foreground = null;
        pump();
      };
    }
    function clear() {
      for (const entry of entries.values()) remove(entry, 'cancelled');
    }
    function releaseVisibleBuffer(track) {
      const entry = entries.get(keyOf(track));
      if (entry?.priority !== priorities.visible) return;
      entry.wantBuffer = false;
      dropStandby(entry);
    }
    function clearBuffer() {
      for (const entry of standbys.keys()) dropStandby(entry);
    }
    return { keyOf, state, request, take, cancel, invalidate: cancel, beginPlay, clear, clearBuffer, releaseVisibleBuffer };
  }

  return { identify, enrolled, create, priorities };
})();
