const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

require('../frontend/playback-preparation.js');
const { create, identify, enrolled } = globalThis.PlaybackPreparation;
const html = fs.readFileSync(path.join(__dirname, '../frontend/index.html'), 'utf8');
const local = id => ({ id, artist: 'Yanix', title: 'Алкоголь', duration: 200 });
const external = (id, fields = {}) => ({
  provider: 'yandex', source_id: id, playback_id: 'recording:' + id, playback_ticket: 'fixture', ...fields,
});
const settle = () => new Promise(resolve => setImmediate(resolve));

test('exact aliases can identify a recording across surfaces without sharing transport', () => {
  const file = identify({ ...local(321), yandex_track_id: '82789853' });
  const card = identify(external('82789853', { id: 155, imported_card: true }));
  assert.equal(file.recordingKey, card.recordingKey);
  assert.notEqual(file.deliveryKey, card.deliveryKey);
  assert.equal(identify({ provider: 'hitmo', source_id: 'hitmo:/song/28554623',
    playback_ticket: 'fixture' }).recordingKey, 'hitmo:28554623');
  assert.equal(identify({ provider: 'soundcloud', source_id: 'sc:yanix/salut',
    playback_ticket: 'fixture' }).recordingKey, 'soundcloud:sc:yanix/salut');
  assert.equal(identify({ artist: 'GUF', title: 'Ice Baby' }), null);
  assert.notEqual(identify(external('82789854', { title: 'Алкоголь (Clean)' })).recordingKey,
    card.recordingKey);
  assert.equal(enrolled(external('82789853'), { mode: 'selected', recording_keys: ['yandex:82789853'] }), true);
  assert.equal(enrolled(external('1', { artists: [{ id: '32' }] }),
    { mode: 'selected', yandex_artist_ids: ['32'] }), true);
  assert.equal(enrolled(local(321), { mode: 'off' }), false);
  assert.equal(enrolled(local(123), { mode: 'all' }), true);
});

test('single resolver deduplicates, promotes next and yields to foreground Play', async () => {
  const calls = [];
  const jobs = [];
  const coordinator = create({
    resolve(track, { signal }) {
      calls.push(track.id);
      return new Promise((resolve, reject) => {
        signal.addEventListener('abort', reject, { once: true });
        jobs.push(() => resolve({ result: { generation: 'g' }, expiresAt: Date.now() + 10000 }));
      });
    },
  });
  try {
    coordinator.request(local(1));
    coordinator.request(local(2));
    coordinator.request(local(3));
    coordinator.request(local(3), { priority: 'following' });
    coordinator.cancel(local(3), { priority: 'visible' });
    await settle();
    assert.deepEqual(calls, [1]);
    const finish = coordinator.beginPlay();
    await settle();
    assert.equal(coordinator.state(local(1)), 'unknown');
    assert.equal(coordinator.state(local(2)), 'unknown');
    assert.equal(coordinator.state(local(3)), 'queued');
    coordinator.request(local(3), { priority: 'next' });
    finish();
    await settle();
    assert.deepEqual(calls, [1, 3]);
    jobs.at(-1)();
    await settle();
    assert.equal(coordinator.take(local(3)).result.generation, 'g');
  } finally {
    coordinator.clear();
  }
});

test('buffer ownership transfers once and an expired or failed plan can be prepared again', async () => {
  let now = 100;
  let attempts = 0;
  let detached = 0;
  let disposed = 0;
  const track = local(321);
  const coordinator = create({
    now: () => now,
    resolve: () => ++attempts === 2 ? Promise.reject(new Error('unavailable')) :
      { result: { url: '/example', confirmation: 'fixture' }, expiresAt: now + 10000 },
    buffer: () => ({
      audio: {}, ready: Promise.resolve(), detach: () => detached++, dispose: () => disposed++,
    }),
  });
  try {
    coordinator.request(track, { wantBuffer: true });
    await settle();
    assert.equal(coordinator.state(track), 'buffer_ready');
    assert.ok(coordinator.take(track).audio);
    assert.equal(coordinator.take(track).result.confirmation, undefined);
    assert.equal(detached, 1);
    now += 10001;
    assert.equal(coordinator.state(track), 'expired');
    coordinator.request(track);
    await settle();
    assert.equal(coordinator.take(track), null);
    coordinator.request(track, { wantBuffer: true });
    await settle();
    coordinator.invalidate(track);
    assert.equal(disposed, 1);
  } finally {
    coordinator.clear();
  }
});

test('the first two queue tracks get separate buffers and the following one survives Play', async () => {
  const disposed = [];
  const coordinator = create({
    resolve: track => ({ result: { url: '/stream/' + track.id }, expiresAt: Date.now() + 10000 }),
    buffer: track => ({
      audio: { id: track.id }, ready: Promise.resolve(), detach() {}, dispose: () => disposed.push(track.id),
    }),
  });
  try {
    coordinator.request(local(1), { priority: 'next', wantBuffer: true });
    coordinator.request(local(2), { priority: 'following', wantBuffer: true });
    await settle();
    assert.equal(coordinator.state(local(1)), 'buffer_ready');
    assert.equal(coordinator.state(local(2)), 'buffer_ready');
    assert.equal(coordinator.take(local(1)).audio.id, 1);
    const finish = coordinator.beginPlay(local(2));
    assert.equal(coordinator.state(local(2)), 'buffer_ready');
    finish();
    assert.equal(coordinator.take(local(2)).audio.id, 2);
    assert.deepEqual(disposed, []);
  } finally {
    coordinator.clear();
  }
});

test('the common queue scheduler prepares two tracks in Wave, playlists, albums and search', async () => {
  const source = html.slice(html.indexOf('let nextPreparation;'), html.indexOf('function cancelPlaybackLookup('));
  for (const kind of ['wave', 'playlist', 'album', 'likes', null]) {
    const audioQueue = [local(1), local(2), local(3)];
    const tasks = [];
    const requests = [];
    const sandbox = {
      Date, Math, audioQueue, currentAudioIndex: 0, displayedTrack: audioQueue[0],
      isPlaying: true, playbackRequest: 1, startedPlaybackRequest: 1, repeatMode: 'off',
      isShuffle: false, shuffleHistory: [], shuffleHistoryIndex: -1,
      queueCollection: kind && { kind, queue: audioQueue },
      setTimeout: task => tasks.push(task),
      catalogPreparation: {
        queueEligible: () => true,
        request: (track, options) => requests.push([track.id, options.priority, options.wantBuffer]),
      },
    };
    vm.runInNewContext(source + '\nscheduleNextPreparation()', sandbox);
    await tasks[0]();
    assert.deepEqual(requests, [[2, 'next', true], [3, 'following', true]]);
  }
});

test('all eight Yanix controls resolve through the existing pilot branches', async () => {
  const calls = [];
  const ready = url => ({ status: 'ready', url, confirmation: 'fixture' });
  const sandbox = {
    Date, AbortController, setTimeout, clearTimeout, location: { href: 'https://test.invalid/' }, URL,
    document: { hidden: false },
    requestTrackPreparation: track => {
      calls.push('local:' + track.id);
      return ready('https://test.invalid/local');
    },
    externalPlaybackPost: (endpoint, track) => {
      assert.equal(endpoint, '');
      calls.push('external:' + track.source_id);
      return ready('https://test.invalid/external');
    },
    currentStreamUrl: track => track.stream_url,
  };
  const pilotSource = html.slice(html.indexOf('const yanixPilot ='), html.indexOf('const catalogPreparation ='));
  const pilot = vm.runInNewContext(pilotSource + '\nyanixPilot', sandbox);
  const tracks = [
    local(321), local(324), local(331), local(812),
    external('23090233', { title: 'Салют' }),
    external('39049415', { artist: 'Yanix, FLESH', title: 'Что ты с собой сделал' }),
    external('37388839', { artist: 'Thomas Mraz, Yanix', title: 'Когда Она Проходит Мимо' }),
    external('71605950', { title: 'Mamacita' }),
  ];
  tracks.forEach(track => pilot.warm(track));
  await settle();
  assert.deepEqual(calls, tracks.map(track => pilot.key(track)));
  tracks.forEach(track => assert.ok(pilot.take(track).result.url));
  const unrelated = external('1001', { artist: 'GUF', title: 'Ice Baby' });
  assert.equal(pilot.take(unrelated), undefined);
  assert.equal(enrolled(unrelated, { mode: 'all' }), true);
});
