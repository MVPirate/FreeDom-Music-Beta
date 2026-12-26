const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');

const html = fs.readFileSync(require('node:path').join(__dirname, '../frontend/index.html'), 'utf8');
const source = html.slice(html.indexOf('let waveLoading = false;'),
  html.indexOf('const volumeStorageKey'));

function fixture(unavailable = [], pendingSelection = false) {
  let time = 0;
  const timers = new Map();
  const calls = [];
  const playing = [];
  const tracks = [1, 2, 3].map(id => ({ id, playback_ticket: String(id) }));
  const context = vm.createContext({
    tg: { isActive: true }, AbortController, DOMException, Date: { now: () => time }, performance: { now: () => time },
    document: { hidden: false, addEventListener() {}, getElementById: () => ({ classList: { remove() {} } }) },
    setTimeout(fn, delay) { const key = {}; timers.set(key, { fn, delay }); return key; },
    clearTimeout(key) { timers.delete(key); },
    checkedApi: async url => { calls.push(url); return pendingSelection ? new Promise(() => {}) : { tracks }; },
    playbackApi: async (_trace, _stage, url) => {
      calls.push(url);
      return { tracks: url.includes('exclude=') ? [{ id: 2 }, { id: 4 }] : tracks };
    },
    catalogPreparation: { state: () => 'unknown' },
    requestTrackPreparation: async track => unavailable.includes(track.id) ? {} : ({ generation: track.id, ready_for_ms: 12000 }),
    preparationDiagnostic() {}, tracePlayback() {}, finishPlaybackTrace() {},
    preparationReady: plan => plan && plan.expiresAt > time,
    startPlaybackTrace: () => ({}), reconsiderNextPreparation() {},
    showToast: message => assert.fail(message),
    currentArtistView: null, playbackRequest: 0, queueCollection: null, audioQueue: [],
    currentAudioIndex: 0, isPlaying: false, isShuffle: false, artistPlayback: null, nextPreparation: null,
    playCurrentTrack() { playing.push(context.audioQueue[context.currentAudioIndex].id); },
  });
  vm.runInContext(source, context);
  return {
    calls, playing, context,
    run: code => vm.runInContext(code, context),
    async warm(at) {
      const timer = [...timers.entries()].find(([, task]) => task.delay === 1500);
      timers.delete(timer[0]);
      time = 1500;
      timer[1].fn();
      await new Promise(setImmediate);
      time = at;
    },
  };
}

for (const at of [0, 3000, 10000, 18000, 60000, 300000]) {
  test(`Wave click at ${at} ms consumes only a current preparation`, async () => {
    const app = fixture();
    app.run('enableWavePreparation(true)');
    if (at) await app.warm(at);
    await app.run('startWave()');
    assert.deepEqual(app.playing, [1]);
    assert.equal(app.calls.length, at === 300000 ? 2 : 1);
    const generation = app.run('takeWavePreparation(audioQueue[0], null)?.generation');
    assert.equal(generation, at === 3000 || at === 10000 ? 1 : undefined);
  });
}

for (const at of [0, 10000, 30000, 120000, 140000]) {
  test(`Lab Wave separates selection and link validity at ${at} ms`, async () => {
    const app = fixture();
    app.run('setWaveLab(true)');
    if (at) await app.warm(at);
    await app.run('startWave()');
    assert.deepEqual(app.playing, [1]);
    assert.equal(app.calls.length, at === 140000 ? 2 : 1);
    assert.equal(app.run('takeWavePreparation(audioQueue[0], null)?.generation'), at === 10000 ? 1 : undefined);
  });
}

test('refill appends distinct tracks once and ignores an old queue', async () => {
  const app = fixture();
  app.run('enableWavePreparation(true)');
  await app.run('startWave()');
  app.run('warmWaveRefill(queueCollection); warmWaveRefill(queueCollection)');
  await new Promise(setImmediate);
  assert.equal(app.run('audioQueue.map(t => t.id).join()'), '1,2,3,4');
  assert.equal(app.calls.filter(url => url.includes('exclude=')).length, 1);
  app.run('queueCollection.refillRetryAt = 0; warmWaveRefill(queueCollection); audioQueue = [{id: 5}]');
  await new Promise(setImmediate);
  assert.equal(app.run('audioQueue.map(t => t.id).join()'), '5');
});

test('Wave starts with the first ready recommendation if the top candidate failed', async () => {
  const app = fixture([1]);
  app.run('enableWavePreparation(true)');
  await app.warm(3000);
  await app.run('startWave()');
  assert.deepEqual(app.playing, [2]);
  assert.equal(app.run('audioQueue.map(t => t.id).join()'), '2,1,3');
});

test('Wave click starts a foreground selection while background selection is pending', async () => {
  const app = fixture([], true);
  app.run('enableWavePreparation(true)');
  await app.warm(3000);
  await app.run('startWave()');
  assert.deepEqual(app.calls, ['/api/wave?limit=10&purpose=wave', '/api/wave?limit=3']);
  assert.deepEqual(app.playing, [1]);
});
