/* global checkedApi, closePlayer, setWaveLab, visiblePreparation */
(() => {
  const endpoint = '/api/admin/playback-lab';
  const modes = { A: 'Обычный запрос', B: 'Готовая ссылка', C: 'Аудиобуфер', D: 'Файл VPS' };
  const historyKey = 'freedom-playback-lab-v1';
  const preparationLifetime = 15000;
  const minimumBuffer = 2;
  let dialog;
  let visibleTrial = false;
  let waveTrial = false;

  function bufferedStart(audio) {
    const ranges = audio?.buffered;
    for (let index = 0; index < (ranges?.length || 0); index++) {
      if (ranges.start(index) <= 0.05 && ranges.end(index) > 0) return ranges.end(index);
    }
    return 0;
  }

  function release(audio) {
    if (!audio) return;
    audio.pause();
    audio.removeAttribute('src');
    audio.load();
    audio.remove();
  }

  function makeAudio(preload) {
    const audio = document.createElement('audio');
    audio.preload = preload;
    audio.hidden = true;
    dialog.append(audio);
    return audio;
  }

  function waitUntil(audio, events, predicate, signal, timeout, failure) {
    return new Promise((resolve, reject) => {
      const cleanup = () => {
        clearTimeout(timer);
        for (const event of events) audio.removeEventListener(event, check);
        audio.removeEventListener('error', error);
        signal.removeEventListener('abort', abort);
      };
      const finish = (callback, value) => {
        cleanup();
        callback(value);
      };
      const check = () => { if (predicate()) finish(resolve); };
      const error = () => finish(reject, new Error('media_' + (audio.error?.code || 'error')));
      const abort = () => finish(reject, signal.reason);
      const timer = setTimeout(() => finish(reject, new Error(failure)), Math.max(0, timeout));
      for (const event of events) audio.addEventListener(event, check);
      audio.addEventListener('error', error);
      signal.addEventListener('abort', abort, { once: true });
      if (signal.aborted) abort();
      else if (audio.error) error();
      else check();
    });
  }

  async function resolveCard(card, slot, signal, { vps = false, retry, refresh } = {}) {
    const started = performance.now();
    let responseMs;
    const data = await checkedApi(endpoint + '/resolve', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal,
      body: JSON.stringify({ slot, vps, retry, refresh, ticket: card.playback_ticket || undefined,
        track_id: card.playback_ticket ? undefined : card.id,
        native_hls: !!document.createElement('audio').canPlayType('application/vnd.apple.mpegurl') }),
    }, () => { responseMs = Math.round(performance.now() - started); });
    if (data.status !== 'ready' || !data.url) {
      throw Object.assign(new Error(data.status || 'unavailable'), { responseMs });
    }
    return { ...data, responseMs };
  }

  function readHistory() {
    try { return JSON.parse(localStorage.getItem(historyKey)) || []; }
    catch { return []; }
  }

  function saveHistory(series) {
    const history = readHistory().filter(entry => entry.id !== series.id);
    try { localStorage.setItem(historyKey, JSON.stringify([series, ...history].slice(0, 10))); }
    catch { /* The active series remains available when storage is disabled. */ }
  }

  function summarize(rows) {
    const tried = rows.filter(row => !['cancelled', 'vps_not_allowed'].includes(row.outcome));
    const times = tried.filter(row => row.outcome === 'started' && !row.wrong_version)
      .map(row => row.progress_ms).sort((a, b) => a - b);
    const middle = Math.floor(times.length / 2);
    const median = times.length ? (times[middle] + times[Math.ceil(times.length / 2) - 1]) / 2 : '—';
    const p95 = times[Math.ceil(times.length * .95) - 1] ?? '—';
    const failed = tried.length - times.length;
    return `Успешно ${times.length}/${tried.length} · ошибки ${tried.length ? Math.round(100 * failed / tried.length) : '—'}% · медиана ${median} мс · p95 ${p95} мс · ≤600 мс ${times.filter(ms => ms <= 600).length} · >3 с ${times.filter(ms => ms > 3000).length} · >5 с ${times.filter(ms => ms > 5000).length}`;
  }

  async function openLab(config) {
    if (dialog?.open) return;
    dialog = document.createElement('dialog');
    dialog.className = 'admin-card playback-lab';
    dialog.innerHTML = `
      <h2>Лаборатория воспроизведения</h2>
      <button class="ui-button" data-lab="close">Закрыть</button>
      <p>Выберите трек. Для сравнения A/B/C оставьте ту же карточку.</p>
      <label>Трек <select data-lab="slot"></select></label>
      <label>Каталог <select data-lab="provider"><option value="auto">Авто</option><option value="local">FreeDom</option>
        <option value="yandex">Яндекс Музыка</option><option value="soundcloud">SoundCloud</option>
        <option value="hitmo">Hitmo</option></select></label>
      <button class="ui-button" data-lab="catalog">Найти карточки</button>
      <label>Карточка <select data-lab="card" disabled></select></label>
      <label>Режим <select data-lab="mode"></select></label>
      <button class="ui-button" data-lab="prepare" disabled>Подготовить выбранный трек</button>
      <button class="ui-button primary" data-lab="play" disabled>Включить</button>
      <p data-lab="status" role="status"></p>
      <p data-lab="ready" aria-live="polite"></p>
      <button class="ui-button" data-lab="next">Следующая</button>
      <button class="ui-button" data-lab="stop">Остановить</button>
      <label><input type="checkbox" data-lab="auto"> Автопереход на следующую выбранную карточку</label>
      <label><input type="checkbox" data-lab="visible"> Подготовка ссылок на видимых тестовых карточках</label>
      <label><input type="checkbox" data-lab="wave"> Подборка «Моя волна» на 135 секунд</label>
      <button class="ui-button" data-lab="ping">Замер до VPS</button>
      <button class="ui-button" data-lab="new">Новая серия</button>
      <button class="ui-button" data-lab="export">Скопировать серии</button>
      <div data-lab="summary"></div>
      <div data-lab="rows"></div>
      <details><summary>Предыдущие серии</summary><div data-lab="history"></div></details>`;
    const element = name => dialog.querySelector(`[data-lab="${name}"]`);
    for (const control of dialog.querySelectorAll('select, button')) {
      control.style.minHeight = '44px';
      control.style.fontSize = '16px';
    }
    const slotInput = element('slot');
    const cardInput = element('card');
    const modeInput = element('mode');
    const status = element('status');
    const ready = element('ready');
    const cards = new Map();
    const selected = new Map();
    const blocked = new Set(config.blocked);
    const seen = new Set();
    const session = new AbortController();
    let preparation, active, listing;
    let series = newSeries();
    let closed = false;
    const now = () => performance.now();
    const slot = () => Number(slotInput.value);
    const mode = () => modeInput.value;
    const card = () => selected.get(slot());
    const keyOf = (track, index) => `${index}:${track.id || ''}:${track.provider || ''}:${track.source_id || ''}`;
    const label = track => `${track.artist} — ${track.title}`;
    const addOption = (select, value, title) => select.add(new Option(title, value));

    function newSeries() {
      return { id: Date.now() + '-' + Math.random().toString(36).slice(2, 8),
        created: new Date().toISOString(), rows: [] };
    }

    function render() {
      const rows = element('rows');
      rows.replaceChildren();
      element('summary').replaceChildren();
      for (const [bucket, sample] of Object.entries(groupRows(series.rows))) {
        const summary = document.createElement('p');
        summary.textContent = bucket + ' · ' + summarize(sample);
        element('summary').append(summary);
      }
      for (const row of series.rows.slice(-12).reverse()) {
        const details = document.createElement('details');
        const summary = document.createElement('summary');
        summary.textContent = `${row.track} · ${row.mode} → ${row.actual} · ${row.outcome}${row.progress_ms == null ? '' : ' · ' + row.progress_ms + ' мс'}`;
        const timings = document.createElement('p');
        timings.textContent = row.attempts.map((attempt, index) => [
          `Попытка ${index + 1}`, attempt.provider, attempt.format, attempt.route, attempt.failure,
          `API ${attempt.api_ms ?? '—'} мс`, `сервер ${attempt.server_ms ?? '—'} мс`,
          `метаданные ${attempt.metadata_ms ?? '—'} мс`, `playing ${attempt.playing_ms ?? '—'} мс`,
          `ограничитель ${attempt.timing?.yandex_rate_wait ?? '—'} мс`,
          `очередь Яндекса ${attempt.timing?.yandex_lock_wait ?? '—'} мс`,
          `запросы Яндекса ${attempt.timing?.yandex_network ?? '—'} мс`,
          `память ${attempt.memory == null ? '—' : attempt.memory ? 'да' : 'нет'}`,
          `ссылка ${attempt.prepared_link ? 'готова до Play' : 'после Play'}`, attempt.cache,
          `буфер ${attempt.buffer_s ?? 0} с`, `трафик ${attempt.bytes ?? 'неизвестен'}`,
        ].filter(Boolean).join(' · ')).join('\n');
        const wrong = document.createElement('button');
        wrong.className = 'ui-button';
        wrong.textContent = row.wrong_version ? 'Отмечена другая версия' : 'Другая версия';
        wrong.disabled = !!row.wrong_version;
        wrong.onclick = () => { row.wrong_version = true; saveHistory(series); render(); };
        details.append(summary, timings, wrong);
        rows.append(details);
      }
      const history = element('history');
      history.replaceChildren();
      for (const previous of readHistory().filter(entry => entry.id !== series.id)) {
        const line = document.createElement('p');
        line.textContent = new Date(previous.created).toLocaleString('ru') + ' · ' + summarize(previous.rows);
        history.append(line);
      }
    }

    function groupRows(rows) {
      const groups = {};
      for (const row of rows) {
        const key = `${row.actual} · ${row.trigger} · ${row.repeat ? 'повтор' : 'первый'}`;
        (groups[key] ??= []).push(row);
      }
      return groups;
    }

    function clearPreparation(message = '') {
      const old = preparation;
      preparation = null;
      if (old) {
        old.controller.abort();
        clearTimeout(old.expiryTimer);
        release(old.audio);
      }
      ready.textContent = message;
    }

    function refreshControls() {
      const options = cards.get(slot()) || [];
      cardInput.replaceChildren();
      addOption(cardInput, '', 'Выберите точную версию');
      options.forEach((track, index) => addOption(cardInput, index,
        (track.provider || "FreeDom") + " · " + label(track) + ` · ${track.duration || '?'} с · ${track.source_id || track.id || '—'}`));
      const index = options.indexOf(card());
      cardInput.value = index < 0 ? '' : String(index);
      cardInput.disabled = !options.length;
      element('play').disabled = !card();
      element('prepare').disabled = !card() || !['B', 'C'].includes(mode());
      element('catalog').disabled = blocked.has(slot());
    }

    async function listCards(provider) {
      listing?.abort();
      const controller = new AbortController();
      listing = controller;
      const index = slot();
      clearPreparation();
      selected.delete(index);
      cards.delete(index);
      refreshControls();
      const errors = [];
      const sources = provider === 'auto' ? ['bound', 'yandex', 'local', 'soundcloud', 'hitmo'] : [provider];
      for (const source of sources) {
        const catalog = ({ bound: 'FreeDom по ID', local: 'FreeDom', yandex: 'Яндекс Музыка', soundcloud: 'SoundCloud', hitmo: 'Hitmo' })[source];
        status.textContent = 'Ищем карточку · ' + catalog;
        try {
          const result = await checkedApi(endpoint + '/cards/' + index + '?provider=' + source,
            { signal: controller.signal });
          if (controller.signal.aborted || slot() !== index) return;
          if (!result.cards.length) {
            errors.push(catalog + ' · ' + (result.reason || 'Запись не найдена.'));
            continue;
          }
          cards.set(index, result.cards);
          if (result.cards.length === 1 && ['bound', 'yandex'].includes(source)) selected.set(index, result.cards[0]);
          status.textContent = card() ? 'Карточка выбрана · ' + catalog : 'Нет подтверждённой привязки. Проверьте длительность и выберите карточку по ID.';
          refreshControls();
          return;
        } catch (error) {
          if (controller.signal.aborted || slot() !== index) return;
          errors.push(catalog + ' · ' + ([401, 403].includes(error.status) ? 'Нет доступа.' : error.message));
          if ([401, 403, 404].includes(error.status)) break;
        }
      }
      status.textContent = errors.join(' ');
    }

    function nextSlot(index) {
      return [...selected.keys()].filter(candidate => candidate > index).sort((a, b) => a - b)[0];
    }

    async function prepare(track, index, chosen) {
      clearPreparation();
      const controller = new AbortController();
      const started = now();
      const plan = { controller, track, index, chosen, expires: started + preparationLifetime };
      preparation = plan;
      plan.expiryTimer = setTimeout(() => {
        if (preparation === plan) clearPreparation('Подготовка устарела. Можно повторить.');
      }, preparationLifetime);
      ready.textContent = 'Готовим ' + track.title + '…';
      try {
        plan.result = await resolveCard(track, index, controller.signal);
        if (preparation !== plan) return;
        if (chosen === 'B') {
          ready.textContent = 'Ссылка готова · ' + track.title;
          return;
        }
        const audio = makeAudio('auto');
        plan.audio = audio;
        audio.src = plan.result.url;
        await waitUntil(audio, ['progress', 'loadeddata', 'canplay', 'canplaythrough'],
          () => audio.readyState >= 2 && bufferedStart(audio) >= 10, controller.signal, 5000, 'preload_deadline');
      } catch (error) {
        if (preparation !== plan) return;
        if (!plan.result) {
          clearPreparation('Источник не подготовлен. Доступен запуск обычным запросом.');
          return;
        }
      }
      if (preparation !== plan) return;
      const buffer = bufferedStart(plan.audio);
      if (plan.audio) plan.audio.preload = 'none';
      if (buffer < minimumBuffer || plan.audio?.error) {
        release(plan.audio);
        plan.audio = null;
      }
      ready.textContent = plan.audio ? `${track.title} · буфер ${buffer.toFixed(1)} с` :
        'Буфер не готов. Доступна готовая ссылка · ' + track.title;
    }

    function stop() {
      if (!active) return;
      active.controller.abort();
      clearTimeout(active.deadline);
      release(active.audio);
      active = null;
    }

    async function play(track, trackSlot, trigger) {
      const pressed = now();
      const currentSeries = series;
      const chosen = mode();
      const prepared = preparation;
      const usable = prepared?.track === track && prepared.chosen === chosen && prepared.result &&
        pressed < prepared.expires && ['B', 'C'].includes(chosen);
      const warmAudio = usable && chosen === 'C' && prepared.audio?.readyState >= 2 &&
        !prepared.audio.error && bufferedStart(prepared.audio) >= minimumBuffer ? prepared.audio : null;
      if (warmAudio) prepared.audio = null;
      clearPreparation();
      stop();
      closePlayer();
      const controller = new AbortController();
      const signal = controller.signal;
      const identity = keyOf(track, trackSlot);
      const row = { track: label(track), recording: identity, mode: chosen,
        actual: warmAudio ? 'C' : usable ? 'B' : chosen === 'D' ? 'D' : 'A',
        trigger, repeat: seen.has(identity), attempts: [], outcome: 'cancelled' };
      seen.add(identity);
      const current = { controller, audio: warmAudio, slot: trackSlot, deadline: setTimeout(
        () => controller.abort(new Error('startup_budget')), 18000) };
      active = current;
      let info = usable ? prepared.result : null;
      let retry, refresh;
      const elapsed = () => Math.round(now() - pressed);
      status.textContent = 'Запускаем ' + track.title + '…';
      try {
        for (let index = 0; index < 5; index++) {
          const attempt = {};
          row.attempts.push(attempt);
          const preparedLink = Boolean(info);
          let audio = current.audio;
          try {
            signal.throwIfAborted();
            info ??= await resolveCard(track, trackSlot, signal, { vps: chosen === 'D', retry, refresh });
            signal.throwIfAborted();
            Object.assign(attempt, { route: info.route, provider: info.provider, format: info.format,
              server_ms: info.server_ms, timing: info.timing, memory: info.memory, cache: info.cache,
              api_ms: info.responseMs, prepared_link: preparedLink,
              buffer_s: Number(bufferedStart(audio).toFixed(2)), ready_state: audio?.readyState ?? 0 });
            const attemptStarted = now();
            if (!audio) {
              audio = current.audio = makeAudio('auto');
              audio.src = info.url;
            }
            attempt.source_ms = elapsed();
            const remaining = () => 12000 - (now() - attemptStarted);
            if (audio.readyState < 1) {
              await waitUntil(audio, ['loadedmetadata'], () => audio.readyState >= 1,
                signal, remaining(), 'metadata_timeout');
            }
            attempt.metadata_ms = elapsed();
            if (!Number.isFinite(audio.duration) ||
                (info.duration > 0 && Math.abs(audio.duration - info.duration) > 3)) {
              throw new Error('duration_mismatch');
            }
            const startedAt = audio.currentTime;
            const observer = new AbortController();
            const playing = () => { attempt.playing_ms ??= elapsed(); };
            const mediaMark = event => { attempt[event.type + '_ms'] ??= elapsed(); };
            audio.addEventListener('playing', playing, { signal: observer.signal });
            for (const name of ['loadeddata', 'canplay', 'stalled', 'waiting']) {
              audio.addEventListener(name, mediaMark, { signal: observer.signal });
            }
            try {
              attempt.play_call_ms = elapsed();
              const progress = waitUntil(audio, ['playing', 'timeupdate'],
                () => attempt.playing_ms != null && !audio.paused && !audio.seeking && audio.currentTime > startedAt,
                observer.signal, remaining(), 'progress_timeout');
              const cancel = () => observer.abort(signal.reason);
              signal.addEventListener('abort', cancel, { once: true });
              try {
                await Promise.all([audio.play(), progress]);
              } finally {
                signal.removeEventListener('abort', cancel);
              }
            } finally {
              observer.abort();
            }
            row.progress_ms = elapsed();
            row.outcome = 'started';
            const resource = info.format !== 'hls' &&
              performance.getEntriesByName(audio.currentSrc, 'resource')
                .filter(entry => entry.startTime >= attemptStarted && entry.transferSize > 0);
            if (resource?.length) attempt.bytes = resource.reduce((sum, entry) => sum + entry.transferSize, 0);
            current.audio.hidden = false;
            current.audio.controls = true;
            status.textContent = `${track.title} · ${row.actual} · ${info.provider || info.route} · позиция пошла через ${row.progress_ms} мс`;
            const following = nextSlot(trackSlot);
            audio.addEventListener('ended', () => {
              if (active !== current || following === undefined || !selected.has(following) || !element('auto').checked) return;
              slotInput.value = String(following);
              refreshControls();
              void play(selected.get(following), following, 'auto');
            }, { once: true });
            if (following !== undefined && element('auto').checked && ['B', 'C'].includes(chosen)) {
              void prepare(selected.get(following), following, chosen);
            }
            return;
          } catch (error) {
            attempt.failure = signal.aborted ? signal.reason?.message : error.name === 'NotAllowedError'
              ? 'autoplay_blocked' : /^[a-z0-9_]+$/.test(error.message) ? error.message : 'request_failed';
            if (error.responseMs != null) attempt.api_ms = error.responseMs;
            if (signal.aborted || error.name === 'NotAllowedError') throw error;
            release(audio);
            current.audio = null;
            if (index === 0 && preparedLink) {
              retry = info?.retry;
              refresh = !!info?.can_refresh && attempt.failure !== 'duration_mismatch';
              attempt.next = retry ? refresh ? 'refresh' : 'fallback' : 'lookup';
              info = null;
              row.actual = 'A';
              continue;
            }
            if (!info?.retry || index === 4) throw error;
            retry = info.retry;
            refresh = !!info.can_refresh && attempt.failure !== 'duration_mismatch';
            attempt.next = refresh ? 'refresh' : 'fallback';
            info = null;
          }
        }
      } catch (error) {
        row.outcome = signal.aborted && signal.reason?.name === 'AbortError' ? 'cancelled' :
          row.attempts.at(-1)?.failure || 'failed';
        if (active === current) {
          status.textContent = row.outcome === 'autoplay_blocked'
            ? 'Telegram заблокировал запуск. Подготовьте запись и нажмите «Включить» ещё раз.'
            : 'Результат · ' + row.outcome;
          stop();
        }
      } finally {
        clearTimeout(current.deadline);
        currentSeries.rows.push(row);
        saveHistory(currentSeries);
        if (!closed) render();
      }
    }

    config.tracks.forEach(([title, artists], index) =>
      addOption(slotInput, index, artists.join(', ') + ' — ' + title + (blocked.has(index) ? ' · исключена' : '')));
    Object.entries(modes).forEach(([value, name]) => addOption(modeInput, value, value + ' — ' + name));
    slotInput.onchange = () => {
      listing?.abort();
      clearPreparation();
      status.textContent = blocked.has(slot()) ? 'Спорная версия. Тест исключён до проверки записи.' : '';
      refreshControls();
      if (!blocked.has(slot()) && !cards.has(slot())) return listCards(element('provider').value);
    };
    cardInput.onchange = () => {
      clearPreparation();
      const track = cardInput.value === '' ? null : cards.get(slot())?.[Number(cardInput.value)];
      if (track) selected.set(slot(), track);
      else selected.delete(slot());
      refreshControls();
    };
    modeInput.onchange = () => { clearPreparation(); refreshControls(); };
    element('catalog').onclick = () => listCards(element('provider').value);
    element('prepare').onclick = () => { if (card()) void prepare(card(), slot(), mode()); };
    element('play').onclick = () => { if (card()) void play(card(), slot(), 'manual'); };
    element('next').onclick = () => {
      const following = nextSlot(active?.slot ?? slot());
      if (following === undefined) {
        status.textContent = 'Для перехода выберите ещё одну карточку ниже по списку.';
        return;
      }
      slotInput.value = String(following);
      refreshControls();
      void play(selected.get(following), following, 'manual-next');
    };
    element('stop').onclick = () => { clearPreparation(); stop(); status.textContent = 'Остановлено.'; };
    element('visible').checked = visibleTrial;
    element('visible').onchange = event => {
      visibleTrial = event.target.checked;
      visiblePreparation.lab(visibleTrial ? config.tracks.filter((track, index) => !blocked.has(index)) : null);
    };
    element('wave').checked = waveTrial;
    element('wave').onchange = event => {
      waveTrial = event.target.checked;
      setWaveLab(waveTrial);
    };
    element('ping').onclick = async () => {
      const start = now();
      try {
        await checkedApi(endpoint, { signal: session.signal, cache: 'no-store' });
        status.textContent = `HTTPS до FreeDom VPS и обратно · ${Math.round(now() - start)} мс`;
      } catch { status.textContent = 'Замер недоступен.'; }
    };
    element('new').onclick = () => {
      if (active && !active.audio?.controls) {
        status.textContent = 'Остановите запуск перед новой серией.';
        return;
      }
      clearPreparation();
      stop();
      series = newSeries();
      // The replay label follows the session, since starting a new series does not clear caches.
      render();
      status.textContent = 'Новая серия. Измените порядок режимов для следующего сравнения.';
      modeInput.selectedIndex = (modeInput.selectedIndex + 1) % modeInput.options.length;
      refreshControls();
    };
    element('export').onclick = async () => {
      const data = JSON.stringify([series, ...readHistory().filter(entry => entry.id !== series.id)], null, 2);
      try {
        await navigator.clipboard.writeText(data);
        status.textContent = 'Серии скопированы.';
      } catch {
        const output = document.createElement('textarea');
        output.value = data;
        output.readOnly = true;
        dialog.append(output);
        output.select();
      }
    };
    element('close').onclick = () => dialog.close();
    dialog.addEventListener('close', () => {
      closed = true;
      session.abort();
      listing?.abort();
      clearPreparation();
      stop();
      dialog.remove();
    }, { once: true });
    document.body.append(dialog);
    refreshControls();
    render();
    dialog.showModal();
    slotInput.onchange();
  }

  window.mountPlaybackLab = (container, config) => {
    if (!container.isConnected || container.querySelector('[data-playback-lab-button]')) return;
    const button = document.createElement('button');
    button.className = 'ui-button';
    button.dataset.playbackLabButton = '';
    button.textContent = '🧪 Лаборатория воспроизведения';
    button.onclick = () => openLab(config);
    container.prepend(button);
  };
})();
