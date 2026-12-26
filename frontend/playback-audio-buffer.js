/* A single reusable standby, with a separate ownership transfer to the player. */
globalThis.PlaybackAudioBuffer = (() => {
  const sources = new WeakMap();
  const absolute = url => new URL(url, location.href).href;
  const minimumSeconds = 0.5;
  let spare;

  function bufferedSeconds(audio, position = 0) {
    for (let i = 0; i < audio.buffered.length; i++) {
      if (audio.buffered.start(i) <= position + 0.05 && audio.buffered.end(i) > position) {
        return audio.buffered.end(i) - position;
      }
    }
    return 0;
  }

  function release(audio) {
    audio.pause();
    audio.onerror = null;
    for (const attr of [...audio.attributes]) {
      if (attr.name.startsWith('on')) audio.removeAttribute(attr.name);
    }
    audio.removeAttribute('src');
    audio.load();
    sources.delete(audio);
    if (!audio.isConnected) spare = audio;
  }

  function check(audio, source, position = 0) {
    if (audio.error) return 'media_error';
    if (Date.now() >= source.expiresAt) return 'expired';
    if (audio.currentSrc !== source.url || audio.readyState < 3) return 'insufficient_data';
    if (!Number.isFinite(audio.duration) ||
        (source.duration && Math.abs(audio.duration - source.duration) > source.tolerance)) return 'duration_mismatch';
    const remaining = audio.duration - position;
    // Some WebKit media backends report HAVE_ENOUGH_DATA with empty TimeRanges.
    // Only accept that signal at the start of the same, duration-checked album track.
    const readyAtStart = source.album && source.duration && position === 0 && audio.currentTime === 0 &&
      audio.readyState === 4 && audio.buffered.length === 0;
    if (remaining <= 0 || (!readyAtStart && bufferedSeconds(audio, position) < Math.min(minimumSeconds, remaining))) {
      return 'insufficient_buffer';
    }
    return null;
  }

  function createAudioBuffer(track, result) {
    const media = track.playback_ticket ? result.preview : result;
    if (!media?.url || !Number.isFinite(media.expiresAt) || media.expiresAt <= Date.now()) return null;
    const source = {
      url: absolute(media.url), format: media.format || 'mp3', expiresAt: media.expiresAt,
      duration: media.duration_ms ? media.duration_ms / 1000 : Number(track.duration) || null,
      album: !!track.albumContext, tolerance: media.duration_ms ? 7 : 3,
    };
    if (track.playback_ticket && !source.duration) return null;
    const audio = spare || new Audio();
    spare = null;
    if (source.format === 'hls' && !audio.canPlayType('application/vnd.apple.mpegurl')) {
      spare = audio;
      return null;
    }
    sources.set(audio, source);
    audio.preload = 'auto';
    audio.playsInline = true;
    let rejectReady, timer;
    function detach() {
      clearTimeout(timer);
      for (const event of ['canplay', 'canplaythrough', 'progress', 'loadedmetadata', 'error']) {
        audio.removeEventListener(event, update);
      }
    }
    let resolveReady;
    function update() {
      const reason = check(audio, source);
      if (!reason) {
        detach();
        resolveReady();
      } else if (['media_error', 'expired', 'duration_mismatch'].includes(reason)) {
        detach();
        rejectReady(new Error(reason));
      }
    }
    const ready = new Promise((resolve, reject) => {
      resolveReady = resolve;
      rejectReady = reject;
      for (const event of ['canplay', 'canplaythrough', 'progress', 'loadedmetadata', 'error']) {
        audio.addEventListener(event, update);
      }
      timer = setTimeout(() => {
        detach();
        reject(new Error('preload_timeout'));
      }, Math.min(10000, source.expiresAt - Date.now()));
    });
    audio.src = source.url;
    return { audio, ready, detach, dispose() {
      detach();
      rejectReady(new Error('cancelled'));
      release(audio);
    } };
  }

  function adoptPreparedAudio(current, candidate, { url, format = 'mp3',
    equalizerEnabled = false, position = 0, report = () => {} }) {
    const source = candidate && sources.get(candidate);
    const reason = equalizerEnabled ? 'equalizer' : !source || candidate === current ||
      candidate.isConnected ? 'no_candidate' :
      source.url !== absolute(url) || source.format !== format ? 'source_changed' :
      check(candidate, source, position);
    report({ used: !reason, reason, seconds: source ? bufferedSeconds(candidate, position) : 0 });
    if (reason) return null;
    current.pause();
    for (const attr of current.attributes) {
      if (attr.name === 'id' || attr.name.startsWith('on')) candidate.setAttribute(attr.name, attr.value);
    }
    candidate.volume = current.volume;
    candidate.muted = current.muted;
    candidate.playbackRate = current.playbackRate;
    candidate.loop = current.loop;
    current.replaceWith(candidate);
    release(current);
    return candidate;
  }

  return { createAudioBuffer, adoptPreparedAudio, release, bufferedSeconds };
})();
