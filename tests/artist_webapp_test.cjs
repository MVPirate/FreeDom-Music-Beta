const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');
const { parseHTML } = require('linkedom');

const html = fs.readFileSync(path.join(__dirname, '../frontend/index.html'), 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
const tick = () => new Promise(resolve => setImmediate(resolve));
const response = data => ({ ok: true, json: async () => data });
const stream = id => `/api/stream/${id}?expires=4102444800&sig=test`;
const track = (id, artist = 'Alpha') => ({
  id, artist, title: `Трек ${id}`, quality: 'Verified', is_liked: false, stream_url: stream(id),
});
const page = (artist, start, count, total, next_offset) => ({
  profile: { artist, latest_track_id: start, track_count: total }, total, next_offset,
  tracks: Array.from({ length: count }, (_, index) => track(start + index, artist)),
});

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve: data => resolve(response(data)) };
}

function app(extraRoutes, { snapshot, homeStatus } = {}) {
  const { window, document } = parseHTML(html);
  Object.defineProperty(window.HTMLElement.prototype, 'innerText', {
    configurable: true, get() { return this.textContent; }, set(text) { this.textContent = text; },
  });
  const location = new URL('https://example.test/');
  const botLinks = [];
  const storage = new Map();
  const storageKey = 'freedom-player:123';
  if (snapshot) storage.set(storageKey, JSON.stringify(snapshot));
  let homeClicks = 0;
  window.Telegram = { WebApp: {
    ready() {}, expand() {}, onEvent() {}, initData: '',
    initDataUnsafe: { user: { id: 123 } },
    isVersionAtLeast: () => homeStatus !== undefined,
    checkHomeScreenStatus: callback => callback(homeStatus),
    addToHomeScreen: () => homeClicks++,
    openTelegramLink(url) { botLinks.push(url); },
  } };
  window.location = location;
  window.scrollTo = () => {};
  const audio = document.getElementById('audio-element');
  audio.canPlayType = () => '';
  const suggestion = document.getElementById('censored-track-form');
  suggestion.reset = () => { suggestion.querySelector('input').value = ''; };
  audio.paused = true;
  audio.currentTime = 0;
  audio.pause = () => { audio.paused = true; };
  Object.defineProperty(audio, 'readyState', { get: () => audio.hasAttribute('src') ? 1 : 0 });
  Object.defineProperty(audio, 'currentSrc', { get: () => audio.src || '' });
  Object.defineProperty(audio, 'src', {
    get: () => audio.getAttribute('src') ?? undefined,
    set: url => {
      audio.setAttribute('src', url);
      audio.duration = 120;
    },
  });
  audio.load = () => { audio.currentTime = 0; audio.duration = NaN; };
  audio.play = async () => {
    audio.paused = false;
    audio.duration = 120;
    run('restoreAudioPosition(document.getElementById("audio-element")); syncTrackRowsPlayback()');
  };
  const requests = [];
  const fetch = async (raw, options) => {
    const url = new URL(raw, location);
    requests.push(url);
    const result = extraRoutes(url, options);
    if (result) return result instanceof Promise ? result : response(result);
    if (url.pathname === '/api/artist_catalog') {
      if (url.searchParams.get('section') === 'albums') return response({ items: [], next_page: null });
      return { ok: false, status: 404, json: async () => ({}) };
    }
    if (url.pathname === '/api/search/external') return response({ items: [], next_page: null });
    if (url.pathname === '/api/trending_artists') return response({ artists: [] });
    if (url.pathname === '/api/profile') return response({ error: 'test' });
    if (url.pathname === '/api/likes') return response({ tracks: [] });
    if (url.pathname.startsWith('/api/like/')) return response({ ok: true });
    throw new Error(`Unexpected request ${url}`);
  };
  const select = document.getElementById('eq-preset');
  select.add = option => select.appendChild(option);
  function Option(label, value) {
    const option = document.createElement('option');
    option.textContent = label;
    option.setAttribute('value', value);
    return option;
  }
  class IntersectionObserver {
    observe() {}
    disconnect() {}
  }
  const context = vm.createContext({
    AbortController, IntersectionObserver,
    window, document, Option, fetch, location, navigator: {}, URL, URLSearchParams, performance, setTimeout, clearTimeout, setInterval, clearInterval,
    console: { ...console, debug() {} },
    localStorage: {
      getItem: key => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: key => storage.delete(key),
    },
  });
  const run = code => vm.runInContext(code, context);
  run(script);
  run('initHomeScreenShortcut(); restorePlayerSnapshot()');
  return { document, audio, requests, botLinks, run, snapshot: () => storage.get(storageKey), homeClicks: () => homeClicks };
}

test('search trends show configured playlist order, empty state and retry', async () => {
  let state = 'failed';
  const entries = [
    { source_id: '13', position: 1, title: 'First from playlist', artist: 'Alpha', track: track(13) },
    { source_id: '7', position: 2, title: 'Second from playlist', artist: 'Beta', track: null },
  ];
  const a = app(url => {
    if (url.pathname === '/api/yandex-trends') {
      if (state === 'failed') return Promise.resolve({ ok: false, status: 503,
        json: async () => ({ detail: 'Попробуйте ещё раз.' }) });
      return { entries: state === 'empty' ? [] : entries };
    }
    if (url.pathname === '/api/trending_artists') return { artists: [
      { artist: 'Alpha', id: '10', cover_url: 'https://avatars.yandex.net/alpha' },
      { artist: 'Beta', id: '20', has_custom_cover: true, cover_url: 'https://avatars.yandex.net/beta' },
    ] };
  });
  await a.run('loadTrending()');
  const images = [...a.document.querySelectorAll('#trending-artists-container img')];
  assert.deepEqual(images.map(img => img.getAttribute('src')), [
    'https://avatars.yandex.net/alpha', '/api/artist_cover?artist=Beta',
  ]);
  await a.run('loadYandexTrends()');
  const retry = a.document.getElementById('yandex-trends-retry');
  assert.equal(retry.hidden, false);
  state = 'ready';
  await a.run('loadYandexTrends()');
  assert.equal(retry.hidden, true);
  assert.equal(a.document.getElementById('yandex-trends-panel').hidden, false);
  assert.deepEqual([...a.document.querySelectorAll('#yandex-trends-list .track-title')].map(row => row.textContent),
    entries.map(entry => entry.title));
  assert.equal(a.document.querySelector('#yandex-trends-list a').getAttribute('href'),
    'https://music.yandex.ru/track/7');
  state = 'empty';
  await a.run('loadYandexTrends()');
  assert.match(a.document.getElementById('yandex-trends-status').textContent, /нет треков/);
  assert.equal(a.document.querySelectorAll('#yandex-trends-list .track-item').length, 0);
});

test('Spotify links appear only when offered and remain external navigation', () => {
  const a = app(() => null);
  const host = a.document.createElement('div');
  host.innerHTML = '<div data-external-playback="fixture"><small class="external-playback-status"></small></div>';
  a.document.body.appendChild(host);
  const status = host.querySelector('small');
  const url = 'https://open.spotify.com/track/' + 'B'.repeat(22);
  a.run(`externalPlaybackStatus({ playback_id: 'fixture', spotify_url: '${url}' }, '')`);
  assert.equal(status.querySelector('a'), null);
  a.run('showToast = () => {}');
  a.run(`externalPlaybackStatus({ playback_id: 'fixture', spotify_url: '${url}' }, 'Нет записи', null, true)`);
  assert.equal(status.querySelector('a').getAttribute('href'), url);
  assert.equal(status.querySelector('a').getAttribute('target'), '_blank');
  a.run("externalPlaybackStatus({ playback_id: 'fixture', spotify_url: 'https://example.test/track/1' }, 'Нет записи', null, true)");
  assert.equal(status.querySelector('a'), null);
  assert.equal(a.audio.src, undefined);
});

test('album admins can submit Spotify while retaining the SoundCloud form', async () => {
  const url = 'https://open.spotify.com/album/' + 'A'.repeat(22);
  const a = app((request, options) => {
    if (request.pathname === '/api/artist_albums/8') {
      return { album: { title: 'Release', source: 'yandex_live', tracks: [] } };
    }
    if (request.pathname === '/api/admin/albums/8/spotify') {
      assert.equal(options.method, 'POST');
      assert.deepEqual(JSON.parse(options.body), { page: url });
      return { matched: 2, total: 3 };
    }
  });
  a.run("currentArtistView = { name: 'Alpha', external: true }; isAdmin = true");
  await a.run("openArtistAlbum(currentArtistView, '8', undefined, 'yandex_live')");
  const [soundcloud, spotify] = a.document.querySelectorAll('.album-contribution form');
  assert.match(soundcloud.textContent, /SoundCloud/);
  spotify.querySelector('input').value = url;
  await spotify.onsubmit({ preventDefault() {} });
  assert.match(spotify.querySelector('[role="status"]').textContent, /2 из 3/);
});

test('search opens the artist, and album rows play the signed tracks in disc order', async () => {
  const a = app((url, options) => {
    if (url.pathname === '/api/search') {
      return { tracks: [{ ...track(1), page_artist: 'Alpha' }], albums: [], next_offset: null, similar_artists: [] };
    }
    if (url.pathname === '/api/artist_tracks') return page('Alpha', 1, 20, 25, 20);
    if (url.pathname === '/api/artist_albums') {
      return { albums: [
        { album_id: '8', title: 'Первый', year: 2024, available_count: 2, track_count: 3, has_cover: true },
        { album_id: '9', title: 'Сингл', release_type: 'single', available_count: 0, track_count: 1 },
      ] };
    }
    const unavailable = { disc: 1, position: 2, title: 'Недостающая запись', artist: 'Alpha', track: null };
    if (url.pathname === '/api/artist_albums/8') {
      return { album: { title: 'Первый', year: 2024, has_cover: true, tracks: [
        { disc: 1, position: 1, title: 'Начало', artist: 'Alpha', track: track(8) },
        unavailable,
        { disc: 2, position: 1, title: 'Финал', artist: 'Alpha', track: track(3) },
      ] } };
    }
    if (url.pathname === '/api/artist_albums/9') return { album: { title: 'Сингл', tracks: [unavailable] } };
    if (url.pathname === '/api/artist_albums/8/contributions') {
      assert.equal(options.method, 'POST');
      assert.equal(url.searchParams.get('artist'), 'Alpha');
      return { start: 'album_code' };
    }
  });
  a.document.getElementById('search-input').value = 'Alpha';
  await a.run('searchMusic()');
  await tick();
  a.document.querySelector('.search-artist-link').click();
  await tick();
  assert.equal(a.document.getElementById('artist-profile-name').textContent, 'Alpha');
  assert.equal(a.document.getElementById('artist-profile-stats').textContent, '25 треков');
  assert.equal(a.document.querySelectorAll('#artist-tracks-list .track-item').length, 20);
  assert.equal(a.document.getElementById('artist-tracks-tab').getAttribute('aria-pressed'), 'true');
  assert.equal(a.document.getElementById('artist-popular-list'), null);

  a.run("selectArtistTab('albums')");
  await tick();
  const albums = a.document.querySelectorAll('.artist-album-card');
  assert.equal(albums.length, 2);
  assert.match(albums[0].textContent, /3 трека/);
  assert.equal(albums[0].querySelector('img').getAttribute('src'), '/api/artist_albums/8/cover?artist=Alpha');
  assert.match(a.document.getElementById('artist-albums-panel').textContent, /Синглы и EP/);
  albums[1].click();
  await tick();
  assert.equal(a.document.querySelectorAll('#artist-album-screen .artist-track-main').length, 0);
  assert.equal(a.document.getElementById('artist-album-screen').hidden, false);
  a.run('closeArtistAlbum()');
  assert.equal(a.document.getElementById('artist-album-screen').hidden, true);
  a.document.querySelector('.artist-album-card').click();
  await tick();
  assert.equal(a.document.querySelectorAll('.artist-disc-heading').length, 2);
  for (const image of a.document.querySelectorAll('#artist-album-screen .track-cover')) {
    assert.equal(image.getAttribute('src'), '/api/artist_albums/8/cover?artist=Alpha');
  }
  const missing = a.document.querySelector('.artist-track-unavailable');
  assert.match(missing.textContent, /Недоступен/);
  assert.equal(missing.querySelector('button'), null);
  const contribution = a.document.querySelector('.album-contribution');
  assert.match(contribution.textContent, /В каталоге FreeDom Music 2 из 3 треков/);
  assert.match(contribution.querySelector('details').textContent, /Недостающая запись/);
  contribution.querySelector('button').click();
  await tick();
  assert.match(contribution.querySelector('[role="status"]').textContent, /Заявка создана/);
  contribution.querySelector('button').click();
  assert.deepEqual(a.botLinks, ['https://t.me/my_freedom_music_bot?start=album_code']);
  const playable = a.document.querySelectorAll('#artist-album-screen .artist-track-main');
  playable[1].click();
  assert.equal(a.audio.src, stream(3));
  playable[0].click();
  assert.equal(a.audio.src, stream(8));
  await a.run('playNextTrack()');
  assert.equal(a.audio.src, stream(3));
  a.document.querySelector('#artist-album-screen [title="Действия"]').click();
  assert.equal(a.document.getElementById('sheet-title').textContent, 'Трек 8');
  await a.document.querySelector('#artist-album-screen [aria-label="Нравится"]').onclick();
  assert.equal(a.requests.at(-1).pathname, '/api/like/8');
  a.run('closeArtistAlbum()');
  assert.equal(a.audio.src, stream(3));
});

test('album queue keeps its cover on play, next, previous and after late recording artwork', async () => {
  const details = deferred();
  const recording = {
    playback_ticket: 'test', playback_id: 'recording', title: 'Внешняя запись', artist: 'Alpha',
  };
  const entry = (position, local, external) => ({
    disc: 1, position, title: local?.title || external.title, artist: 'Alpha', track: local, external,
  });
  const a = app(url => {
    if (url.pathname === '/api/artist_tracks') return page('Alpha', 1, 1, 1, null);
    if (url.pathname === '/api/artist_albums') return { albums: ['first', 'second', 'missing'].map(id => ({
      album_id: id, title: id, source: 'yandex_live',
    })) };
    const id = url.pathname.match(/^\/api\/artist_albums\/(first|second|missing)$/)?.[1];
    if (id) return { album: {
      title: id, source: 'yandex_live', cover_url: id === 'missing' ? null : `https://example.test/${id}.jpg`,
      tracks: [entry(1, track(8)), entry(2, null, id === 'missing'
        ? { ...recording, recording_cover_url: 'https://example.test/recording.jpg' } : recording)],
    } };
    if (url.pathname === '/api/playback/external/cover') return details.promise;
    if (url.pathname === '/api/playback/external') {
      return { status: 'ready', url: '/audio/mock.mp3', provider: 'hitmo', duration: 120 };
    }
  });
  await a.run("viewArtist('Alpha')");
  a.run("selectArtistTab('albums')");
  await tick();
  const open = async id => {
    [...a.document.querySelectorAll('.artist-album-card')].find(card => card.textContent.includes(id)).click();
    await tick();
    return [...a.document.querySelectorAll('#artist-album-screen .artist-track-main')];
  };
  const assertPlayerCover = expected => {
    for (const id of ['player-cover', 'fp-cover']) {
      assert.equal(a.document.getElementById(id).getAttribute('src'), expected);
    }
    assert.equal(a.document.getElementById('fp-bg').style.backgroundImage, `url("${expected}")`);
  };
  const firstCover = 'https://example.test/first.jpg';
  const secondCover = 'https://example.test/second.jpg';
  const recordingCover = 'https://example.test/recording.jpg';
  const first = await open('first');
  first[0].click();
  assertPlayerCover(firstCover);
  await a.run('playNextTrack()');
  assert.equal(a.audio.src, '/audio/mock.mp3');
  assertPlayerCover(firstCover);
  details.resolve({ cover_url: recordingCover, recording_cover_url: recordingCover, verified: true,
    release: { cover_url: 'https://example.test/other.jpg' } });
  await tick();
  assert.equal(first[1].querySelector('img').getAttribute('src'), firstCover);
  assertPlayerCover(firstCover);

  a.run('closeArtistAlbum()');
  const second = await open('second');
  assertPlayerCover(firstCover);
  a.run('openFullPlayer(); closeFullPlayer(); playPrevTrack()');
  assertPlayerCover(firstCover);
  second[0].click();
  assertPlayerCover(secondCover);
  await a.run('playNextTrack()');
  assert.equal(a.audio.src, '/audio/mock.mp3');
  assertPlayerCover(secondCover);

  a.run('closeArtistAlbum()');
  const missing = await open('missing');
  assert.equal(missing[0].querySelector('img').getAttribute('src'), '/api/cover/8');
  assert.equal(missing[1].querySelector('img').getAttribute('src'), recordingCover);
  missing[0].click();
  assertPlayerCover('/api/cover/8');
  a.document.getElementById('player-cover').onerror();
  a.document.getElementById('fp-cover').onerror();
  assertPlayerCover(a.run('catalogPlaceholder'));
  await a.run('playNextTrack()');
  assertPlayerCover(recordingCover);

  a.run('closeArtistAlbum()');
  const reopened = await open('first');
  reopened[1].click();
  await tick();
  await a.run('playNextCollection = true; playNextTrack(true)');
  assert.equal(a.audio.src, stream(8));
  assertPlayerCover(secondCover);
});

test('late artist responses and pagination preserve the visible artist and active audio queue', async () => {
  const delayedArtist = deferred();
  const delayedPage = deferred();
  let nextPage = delayedPage;
  const a = app(url => {
    const artist = url.searchParams.get('artist');
    if (url.pathname === '/api/artist_albums') return { albums: [] };
    if (url.pathname !== '/api/artist_tracks') return;
    if (artist === 'Slow') return delayedArtist.promise;
    if (artist === 'Beta') return page('Beta', 101, 1, 1, null);
    if (url.searchParams.get('offset') === '20') return nextPage.promise;
    return page('Alpha', 1, 20, 25, 20);
  });
  const slow = a.run("viewArtist('Slow')");
  await a.run("viewArtist('Alpha')");
  delayedArtist.resolve(page('Slow', 301, 1, 1, null));
  await slow;
  assert.equal(a.document.getElementById('artist-profile-name').textContent, 'Alpha');
  const row = index => a.document.querySelectorAll('#artist-tracks-list .track-item')[index]
    .querySelector('.search-track-play');
  row(19).click();
  const advance = a.run('playNextTrack()');
  const manual = a.run('loadArtistTrackPage(currentArtistView)');
  assert.equal(a.requests.filter(url => url.searchParams.get('offset') === '20').length, 1);
  await a.run("viewArtist('Beta')");
  delayedPage.resolve(page('Alpha', 21, 5, 25, null));
  await Promise.all([advance, manual]);
  assert.match(row(0).textContent, /101/);
  assert.equal(a.document.querySelectorAll('#artist-tracks-list .track-item').length, 1);
  assert.equal(a.audio.src, stream(21));
  a.run("selectArtistTab('albums')");
  await tick();
  assert.match(a.document.getElementById('artist-albums-panel').textContent, /Альбомы пока не добавлены/);

  nextPage = deferred();
  await a.run("viewArtist('Alpha')");
  row(19).click();
  const staleAdvance = a.run('playNextTrack()');
  await a.run("viewArtist('Beta')");
  row(0).click();
  nextPage.resolve(page('Alpha', 21, 5, 25, null));
  await staleAdvance;
  assert.equal(a.audio.src, stream(101));
  assert.equal(a.run('audioQueue.length'), 1);
});

test('each credited artist in a search result opens their own page', async () => {
  const a = app(url => {
    if (url.pathname === '/api/search') return {
      tracks: [{ ...track(1, 'Alpha, Beta'), page_artist: 'Alpha', page_artists: ['Alpha', 'Beta'] }],
      albums: [], next_offset: null, similar_artists: [],
    };
    if (url.pathname === '/api/artist_tracks') {
      return page(url.searchParams.get('artist'), 1, 1, 1, null);
    }
  });
  a.document.getElementById('search-input').value = 'shared';
  await a.run('searchMusic()');
  await tick();
  const links = [...a.document.querySelectorAll('.search-artist-link')];
  assert.deepEqual(links.map(link => link.textContent), ['Alpha', 'Beta']);
  links[1].click();
  await tick();
  assert.equal(a.document.getElementById('artist-profile-name').textContent, 'Beta');
  assert.equal(a.requests.at(-1).searchParams.get('artist'), 'Beta');
  a.run('closeArtistProfile()');
  links[0].click();
  await tick();
  assert.equal(a.document.getElementById('artist-profile-name').textContent, 'Alpha');
  assert.equal(a.requests.at(-1).searchParams.get('artist'), 'Alpha');
});

test('restores the same title and position on pause, then renews expired stream on play', async () => {
  let lookup = 0;
  const a = app(url => {
    if (url.pathname === '/api/get_stream_url/7') {
      lookup++;
      return {
        track: { ...track(7), duration: 120, title: 'Трек (Live) (Explicit)' },
        url: lookup === 1 ? '/api/stream/7?expires=1' : stream(7),
      };
    }
  }, { snapshot: { id: 7, position: 33 } });
  await tick();
  assert.equal(a.document.getElementById('player-title').textContent, 'Трек (Live)');
  assert.equal(a.document.getElementById('current-time').textContent, '0:33');
  assert.equal(a.audio.paused, true);
  assert.equal(a.audio.getAttribute('src'), null);
  a.run('togglePlay()');
  await tick();
  assert.equal(a.audio.src, stream(7));
  assert.equal(a.audio.currentTime, 33);
  assert.equal(a.audio.paused, false);
  assert.equal(lookup, 2);
  a.audio.currentTime = 41;
  a.run('updateProgress()');
  assert.equal(JSON.parse(a.snapshot()).position, 41);
});

test('clears a removed track and gates the home-screen command by Telegram status', async () => {
  const a = app(url => url.pathname === '/api/get_stream_url/7'
    ? Promise.resolve({ ok: false, status: 404 })
    : undefined, { snapshot: { id: 7, position: 33 }, homeStatus: 'missed' });
  await tick();
  assert.equal(a.snapshot(), undefined);
  assert.equal(a.document.getElementById('player-bar').classList.contains('show'), false);
  const button = a.document.getElementById('add-to-home-screen');
  assert.equal(button.hidden, false);
  button.click();
  assert.equal(a.homeClicks(), 1);
  for (const status of ['unsupported', 'added', undefined]) {
    assert.equal(app(() => null, { homeStatus: status }).document.getElementById('add-to-home-screen').hidden, true);
  }
  assert.equal(app(() => null, { homeStatus: 'unknown' }).document.getElementById('add-to-home-screen').hidden, false);
});

test('playlist highlight follows play, pause, next track and a rerender', async () => {
  const a = app(url => url.pathname === '/api/likes' ? { tracks: [track(1), track(2)] } : undefined);
  await a.run('viewLikedTracks()');
  let rows = a.document.querySelectorAll('#pl-tracks [data-track-id]');
  a.run('playFromList(0)');
  assert.equal(rows[0].classList.contains('is-playing'), true);
  a.run('togglePlay()');
  assert.equal(rows[0].classList.contains('current-track'), true);
  assert.equal(rows[0].classList.contains('is-playing'), false);
  await a.run('playNextTrack()');
  assert.equal(rows[0].classList.contains('current-track'), false);
  assert.equal(rows[1].classList.contains('is-playing'), true);
  await a.run('viewLikedTracks()');
  rows = a.document.querySelectorAll('#pl-tracks [data-track-id]');
  assert.equal(rows[1].classList.contains('is-playing'), true);
});

test('previous restarts the current track at four seconds and goes back before that', async () => {
  const a = app(url => url.pathname === '/api/likes' ? { tracks: [track(1), track(2)] } : undefined);
  await a.run('viewLikedTracks()');
  a.run('playFromList(1)');

  for (const position of [7, 4]) {
    a.audio.currentTime = position;
    a.audio.pause();
    a.run('playPrevTrack()');
    assert.equal(a.audio.currentTime, 0);
    assert.equal(a.audio.src, stream(2));
    assert.equal(a.audio.paused, false);
  }

  a.audio.currentTime = 3.99;
  a.run('playPrevTrack()');
  assert.equal(a.audio.src, stream(1));
});

test('seeking clamps finger movement at both ends of each timeline', () => {
  const a = app(() => null);
  a.audio.duration = 120;
  for (const id of ['progress-bar-container', 'fp-progress-bar-container']) {
    a.document.getElementById(id).getBoundingClientRect = () => ({ left: 25, width: 100 });
  }
  for (const type of ['mini', 'full']) {
    a.run('startSeek({button: 0, clientX: 75, stopPropagation() {}, preventDefault() {}}, ' + JSON.stringify(type) + ')');
    a.run('endSeek({clientX: 130})');
    assert.equal(a.audio.currentTime, 120);
    a.run('startSeek({button: 0, clientX: 25, stopPropagation() {}, preventDefault() {}}, ' + JSON.stringify(type) + ')');
    a.run('endSeek({clientX: 20})');
    assert.equal(a.audio.currentTime, 0);
  }
});

test('reopening mid-playlist restores the queue and starts the next track on ended', async () => {
  const tracks = [track(11), track(12), track(13)];
  const routes = url => {
    if (url.pathname === '/api/playlists/5') return { playlist: { id: 5, title: 'Playlist' }, tracks };
    if (url.pathname === '/api/get_stream_url/12') {
      return { track: { ...tracks[1], duration: 120 }, url: stream(12) };
    }
    if (url.pathname === '/api/get_stream_url/13') {
      return { track: tracks[2], url: stream(13) };
    }
  };
  const original = app(routes);
  await original.run('viewPlaylist(5)');
  original.document.querySelector('[data-playlist-track="1"]').click();
  await tick();
  original.audio.currentTime = 43;
  original.run('savePlayerSnapshot()');
  const snapshot = JSON.parse(original.snapshot());
  assert.deepEqual(snapshot.playlist, { kind: 'playlist', id: 5, index: 1 });

  const reopened = app(routes, { snapshot });
  await tick();
  assert.equal(reopened.audio.paused, true);
  assert.equal(reopened.document.getElementById('current-time').textContent, '0:43');
  reopened.run('togglePlay()');
  await tick();
  assert.equal(reopened.audio.currentTime, 43);
  assert.equal(reopened.audio.src, stream(12));
  await reopened.run('playNextTrack(true)');
  assert.equal(reopened.audio.src, stream(13));
  assert.equal(JSON.parse(reopened.snapshot()).id, 13);
});

test('reopening a liked track restores the rest of the liked playlist', async () => {
  const tracks = [track(11), track(12)];
  const a = app(url => {
    if (url.pathname === '/api/likes') return { tracks };
    if (url.pathname === '/api/get_stream_url/11') {
      return { track: { ...tracks[0], duration: 120 }, url: stream(11) };
    }
  }, { snapshot: { id: 11, position: 24, playlist: { kind: 'likes', index: 0 } } });
  await tick();
  a.run('togglePlay()');
  await tick();
  assert.equal(a.audio.currentTime, 24);
  await a.run('playNextTrack(true)');
  assert.equal(a.audio.src, stream(12));
});


test('imported and external cards open player actions with unavailable downloads disabled', () => {
  const a = app(() => {});
  a.run('renderPlayerTrack({ id: 27, title: "Imported", artist: "Alpha", playback_ticket: "test", imported_card: true })');
  assert.equal(a.document.getElementById('fp-more').hidden, false);
  a.run('showPlayingTrackActions()');
  assert.equal(a.run('currentSheetTrack.id'), 27);
  assert.equal(a.document.getElementById('sheet-download-btn').disabled, true);
  a.run('closeTrackSheet()');
  a.run('renderPlayerTrack({ title: "External", artist: "Alpha", playback_ticket: "test" })');
  assert.equal(a.document.getElementById('fp-more').hidden, false);
  a.run('showPlayingTrackActions()');
  assert.equal(a.run('currentSheetTrack.title'), 'External');
});

test('liking a search card syncs player and menu, survives reopening and can be undone', async () => {
  const external = { provider: 'hitmo', source_id: 'hitmo:42', playback_id: 'recording',
    playback_ticket: 'fixture', title: 'Ок, ок', artist: 'Скриптонит' };
  const saved = { ...external, id: 27, saved_track_id: 27, imported_card: true, download_available: false };
  let liked = false;
  const routes = (url, options) => {
    if (url.pathname === '/api/tracks/external-card') return { track_id: 27 };
    if (url.pathname === '/api/like/27') {
      liked = JSON.parse(options.body).liked;
      return { is_liked: liked };
    }
    if (url.pathname === '/api/likes') return { tracks: liked ? [saved] : [] };
  };
  const a = app(routes);
  a.run(`window.external = ${JSON.stringify(external)};
    document.body.append(renderArtistTrack({ ...window.external, external: window.external }, () => {}));
    renderPlayerTrack({ ...window.external })`);
  const heart = a.document.querySelector('[data-external-playback] [data-track-like]');
  await heart.onclick();
  assert.equal(heart.getAttribute('aria-pressed'), 'true');
  assert.equal(a.document.getElementById('mini-like-btn').getAttribute('aria-pressed'), 'true');
  assert.equal(a.document.getElementById('fp-like-btn').getAttribute('aria-pressed'), 'true');
  a.run('showPlayingTrackActions()');
  assert.equal(a.document.getElementById('sheet-like-btn').getAttribute('aria-pressed'), 'true');
  const reopened = app(routes);
  await reopened.run('initLikes()');
  await reopened.run('activeTab = "playlists"; viewLikedTracks()');
  assert.equal(reopened.document.querySelector('#pl-tracks [data-track-id]').dataset.trackId, '27');
  a.run('addToQueueFromSheet()');
  assert.equal(a.run('audioQueue.at(-1).playback_id'), 'recording');
  await a.run('toggleLikeCurrent()');
  assert.equal(heart.getAttribute('aria-pressed'), 'false');
  assert.equal(a.requests.filter(url => url.pathname === '/api/tracks/external-card').length, 1);
  await reopened.run('viewLikedTracks()');
  assert.equal(reopened.document.querySelector('#pl-tracks [data-track-id]'), null);
  assert.equal(a.requests.some(url => /download|offline|prepare/.test(url.pathname)), false);
});
