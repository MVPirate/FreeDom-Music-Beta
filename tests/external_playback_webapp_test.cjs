const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { execFileSync } = require('node:child_process');
const puppeteer = require('puppeteer-core');

const testRollout = process.argv[2] === 'rollout';
const testPreparation = process.argv[2] === 'prepare' || testRollout;
const testEconomy = process.argv[2] === 'economy';
const testDiagnostics = process.argv[2] === 'diag';
const testOriginal = process.argv[2] === 'original';
const realHitmo = process.argv[2] === 'hitmo' || process.argv.includes('--live-hitmo');
const testHlsMse = process.argv[2] === 'hls-mse';
const testHls = process.argv[2] === 'hls' || testHlsMse;
const testSuggestions = process.argv[2] === 'suggestions';
const testWaveRollout = process.argv[2] === 'wave-rollout';
const testWave = process.argv[2] === 'wave' || testWaveRollout;
const testVisible = process.argv[2] === 'visible';
const testMemory = process.argv[2] === 'memory';
const testSource = process.argv[2] === 'source';
const confirmations = [];
const makeVisibleTrack = (artist, title, id) => ({
  provider: 'yandex', artist, title, duration: 45, duration_ms: 45000, source_id: id,
  playback_ticket: id, playback_id: id,
});
const scriptonite = ['Это любовь', 'Сансара', 'Ламбада', 'Космос', 'Положение']
  .map((title, index) => makeVisibleTrack('Скриптонит', title, 's' + index));
const guf = Array.from({ length: 284 }, (_, index) => makeVisibleTrack('GUF', 'Трек ' + index, 'g' + index));
const hitmo = [
  ['Move Forward', 69, '20260804/Kevin_MacLeod_-_Move_Forward_82051149.mp3'],
  ['Sneaky Snitch', 137, '20251201/Kevin_MacLeod_-_Sneaky_Snitch_80367612.mp3'],
];
const tracks = ['Same Title', 'Same Title', 'Third Recording'].map((title, index) => ({
  provider: 'yandex', artist: 'Example Artist', title, duration: 45,
  duration_ms: 45000, source_id: String(index + 1), playback_ticket: String(index + 1),
  playback_id: String(index + 1).repeat(64),
}));
tracks[0].artists = [{ artist: 'Баста', id: '10' }, { artist: 'Гуф', id: '20' }];
tracks[0].release = { id: '1', artist: 'Баста, Гуф', source: 'yandex_live' };
tracks[1].artists = [{ artist: 'Скриптонит', id: '30' }];
tracks[1].release = { id: '2', artist: 'Скриптонит', source: 'yandex_live' };
tracks[2].artist = 'GUF';
if (testHlsMse) tracks[0].yandex_track_id = '106713244';
const html = fs.readFileSync('frontend/index.html');
const cover = '<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64"><rect width="64" height="64" fill="red"/></svg>';
function wave(seconds) {
  const size = seconds * 8000;
  const audio = Buffer.alloc(44 + size, 128);
  audio.write('RIFF', 0);
  audio.writeUInt32LE(size + 36, 4);
  audio.write('WAVEfmt ', 8);
  audio.writeUInt32LE(16, 16);
  audio.writeUInt16LE(1, 20);
  audio.writeUInt16LE(1, 22);
  audio.writeUInt32LE(8000, 24);
  audio.writeUInt32LE(8000, 28);
  audio.writeUInt16LE(1, 32);
  audio.writeUInt16LE(8, 34);
  audio.write('data', 36);
  audio.writeUInt32LE(size, 40);
  return audio;
}

async function main() {
  const mediaUrls = realHitmo ? await Promise.all(hitmo.map(async ([title, duration, path]) => {
    const response = await fetch('https://ru.hitmox.net/get/music/' + path,
      { method: 'HEAD', redirect: 'manual', signal: AbortSignal.timeout(10000) });
    assert.equal(response.status, 302);
    const url = new URL(response.headers.get('location'));
    assert.equal(url.protocol, 'https:');
    assert.match(url.hostname, /^cdn\d+\.deliciousoranges\.com$/);
    return url.href;
  })) : [];
  if (realHitmo) hitmo.forEach(([title, duration], index) => {
    Object.assign(tracks[index], { title, duration, duration_ms: duration * 1000, artist: 'Kevin MacLeod' });
  });
  const full = wave(45);
  const preview = wave(12);
  const hlsDirectory = testHls ? fs.mkdtempSync(path.join(os.tmpdir(), 'fdm-hls-')) : null;
  let nativeHls;
  let serveHls = false;
  const hlsAttempts = [];
  let expireHls = false;
  if (testHls) {
    try {
      execFileSync('ffmpeg', ['-v', 'error', '-f', 'lavfi', '-i', 'sine=frequency=440',
        '-t', '45', '-c:a', 'aac', '-hls_time', '5', '-hls_playlist_type', 'vod',
        '-hls_segment_type', 'fmp4', 'test.m3u8'], { cwd: hlsDirectory });
    } catch (error) {
      fs.rmSync(hlsDirectory, { recursive: true, force: true });
      throw error;
    }
  }
  const postPaths = [];
  const attempts = [];
  const mediaAndCoverRequests = [];
  let sendFirstCover;
  const artistRequests = [];
  const albumRequests = [];
  const traceRequests = [];
  const uploadedTraces = [];
  const abortedRequests = [];
  const refreshRequests = [];
  const preparations = [];
  const preparedPlays = [];
  const localLookups = [];
  let refusePreparation = false;
  let delayPreparation = false;
  let simulateExpired = false;
  let holdThird = false;
  let racePlayback = false;
  let thirdResponseSent = false;
  const listenRequests = [];
  const waveExclusions = [];
  let slowWaveFailures = false;
  const waveLocal = { id: 21, artist: 'Local Artist', title: 'Local Recording', duration: 45 };
  const suggestions = [];
  const sourceActions = [];
  const visibleBatches = [];
  const visibleReady = new Set();
  const visiblePlays = [];
  let finishOldSuggestion;
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    function send(data) {
      res.setHeader('content-type', 'application/json');
      res.end(JSON.stringify(data));
    }
    if (url.pathname === '/') {
      res.setHeader('content-type', 'text/html; charset=utf-8');
      return res.end(testRollout || testWaveRollout
        ? html.toString().replace('{"mode":"yanix"}<!--playback-rollout-->', '{"mode":"all"}')
        : html);
    }
    if (/^\/assets\/playback-(?:preparation|audio-buffer|card-preparation|wave-preparation)\.js$/.test(url.pathname)) {
      res.setHeader('content-type', 'text/javascript');
      return res.end(fs.readFileSync('frontend/' + path.basename(url.pathname)));
    }
    if (testDiagnostics && url.pathname === '/api/playback/diagnostics') {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      uploadedTraces.push({ auth: req.headers.authorization, body: Buffer.concat(chunks).toString() });
      res.statusCode = 204;
      return res.end();
    }
    if (testHlsMse && url.pathname === '/assets/hls-1.7.5.min.js') {
      res.setHeader('content-type', 'text/javascript');
      return res.end(fs.readFileSync('frontend/vendor/hls-1.7.5.min.js'));
    }
    if (testHls && url.pathname === '/fixture') {
      res.setHeader('content-type', 'text/html');
      return res.end('<audio id="audio" preload="auto" src="/hls/test.m3u8"></audio>');
    }
    if (testHls && url.pathname.startsWith('/hls/') && !url.pathname.endsWith('.wav')) {
      const name = url.pathname.slice('/hls/'.length);
      if (!/^(?:test\.m3u8|init\.mp4|test\d+\.m4s)$/.test(name)) {
        res.statusCode = 404;
        return res.end();
      }
      if (expireHls && name === 'test.m3u8') {
        res.statusCode = 403;
        return res.end();
      }
      res.setHeader('content-type', name.endsWith('.m3u8') ? 'application/vnd.apple.mpegurl' : 'audio/mp4');
      res.setHeader('cache-control', 'no-store');
      return res.end(fs.readFileSync(path.join(hlsDirectory, name)));
    }
    if (url.pathname.endsWith('.wav')) {
      mediaAndCoverRequests.push(url.pathname);
      if (url.pathname === '/broken.wav' || (expireHls && url.pathname === '/hls/full.wav')) {
        res.statusCode = expireHls ? 403 : 404;
        return res.end();
      }
      const media = url.pathname === '/preview.wav' ? preview : full;
      const start = Number(req.headers.range?.match(/^bytes=(\d+)-/)?.[1] || 0);
      res.setHeader('content-type', 'audio/wav');
      res.setHeader('accept-ranges', 'bytes');
      res.setHeader('content-length', media.length - start);
      if (req.headers.range) {
        res.statusCode = 206;
        res.setHeader('content-range', `bytes ${start}-${media.length - 1}/${media.length}`);
      }
      return res.end(media.subarray(start));
    }
    if (url.pathname === '/verified.svg') {
      res.setHeader('content-type', 'image/svg+xml');
      return res.end(cover);
    }
    if (req.method === 'POST') postPaths.push(url.pathname);
    if ((testVisible || testWaveRollout) && url.pathname === '/api/profile') {
      return send({ visible_preparation: testVisible, wave_preparation: testWaveRollout, points: 0, xp: 0, level: 'Новичок' });
    }
    if (testWave && url.pathname === '/api/wave') {
      const exclude = url.searchParams.get('exclude');
      waveExclusions.push(exclude);
      return send({ tracks: !exclude ? [tracks[0], tracks[2], waveLocal]
        : waveExclusions.length === 2 ? [tracks[0], tracks[1]] : [] });
    }
    if (testWave && url.pathname === '/api/wave/listened') {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      listenRequests.push(JSON.parse(Buffer.concat(chunks).toString()));
      return send({ ok: true });
    }
    if (testSuggestions && url.pathname === '/api/track/report-censored') {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      suggestions.push(JSON.parse(Buffer.concat(chunks).toString()));
      if (suggestions.length === 4) {
        await new Promise(resolve => { finishOldSuggestion = resolve; });
        return send({ status: 'review', reason: 'Ответ предыдущей карточки.' });
      }
      if (suggestions.length === 5) return send({ status: 'retry' });
      return send([{ status: 'retry' }, { status: 'review', reason: 'Требуется проверка.' },
                   { status: 'sent' }][suggestions.length - 1]);
    }
    if (testEconomy && url.pathname === '/api/profile') {
      return send({ referral_listening: true, points: 0, xp: 0 });
    }
    if (testSource && url.pathname.startsWith('/api/admin/playback-source-')) {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      sourceActions.push([req.method, url.pathname, JSON.parse(Buffer.concat(chunks).toString())]);
      return send({ ok: true });
    }
    if (testEconomy && url.pathname.startsWith('/api/economy/listen/')) {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      const body = JSON.parse(Buffer.concat(chunks).toString());
      listenRequests.push({ path: url.pathname, body, at: Date.now() });
      return send(body.ticket ? { token: 'test-listen-token-for-recording' } : { accepted: true });
    }
    if (url.pathname.startsWith('/api/playback/external')) {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      const body = JSON.parse(Buffer.concat(chunks).toString());
      const { ticket, retry, refresh, prepared, native_hls } = body;
      if (testMemory && url.pathname.endsWith('/confirm')) {
        confirmations.push(body);
        return send({ recorded: true });
      }
      if (testVisible) {
        if (url.pathname.endsWith('/cover')) return send({});
        if (url.pathname.endsWith('/prepare-visible')) {
          const batch = { tickets: body.tracks.map(track => track.ticket), aborted: false };
          visibleBatches.push(batch);
          res.on('close', () => { batch.aborted = !res.writableEnded; });
          for (const id of batch.tickets) {
            await new Promise(resolve => setTimeout(resolve, 420));
            if (batch.aborted) return;
            visibleReady.add(id);
          }
          return send({ status: 'done', processed: batch.tickets.length });
        }
        if (url.pathname.endsWith('/prepare')) return send({});
        const warm = visibleReady.has(ticket);
        visiblePlays.push({ ticket, warm });
        if (!warm) await new Promise(resolve => setTimeout(resolve, 650));
        return send({ status: 'ready', provider: 'hitmo', url: '/full.wav', duration: 45, retry: 'fixture' });
      }
      if (testWave) {
        if (url.pathname.endsWith('/cover')) return send({});
        if (url.pathname.endsWith('/prepare')) {
          preparations.push(ticket);
          const index = Number(ticket) - 1;
          const ready_for_ms = 60000;
          return send({ generation: 'prepared-' + ticket, ready_for_ms,
            ...(testWaveRollout && ticket !== '3' ? {
              preview: { url: mediaUrls[index] ?? '/full.wav', format: 'mp3', ready_for_ms },
            } : {}),
          });
        }
        attempts.push([ticket, retry, prepared ?? null]);
        if (slowWaveFailures && ticket === '3') {
          setTimeout(() => send({ status: 'unavailable' }), 6500).unref();
          return;
        }
        if (ticket === '3' && retry) return send({ status: 'unavailable' });
        const index = Number(ticket) - 1;
        return send({ status: 'ready', provider: ticket === '3' ? 'soundcloud' : 'hitmo',
          url: ticket === '3' ? '/broken.wav' : mediaUrls[index] ?? '/full.wav',
          duration: tracks[index].duration, retry: 'source-rejected' });
      }
      if (testHls) {
        if (url.pathname.endsWith('/cover')) return send({});
        if (url.pathname.endsWith('/prepare')) {
          hlsAttempts.push(['prepare', ticket, native_hls]);
          return send({ generation: 'prepared-' + ticket });
        }
        hlsAttempts.push(['play', ticket, native_hls, retry, refresh, prepared ?? null]);
        if (serveHls && native_hls && (!retry || refresh)) {
          return send({ status: 'ready', provider: 'soundcloud', format: 'hls', duration: 45,
            url: nativeHls || testHlsMse ? '/hls/test.m3u8?track=' + ticket : '/hls/full.wav',
            retry: refresh ? 'refreshed' : 'expired', can_refresh: !refresh });
        }
        return send({ status: 'ready', provider: 'hitmo', url: '/full.wav', duration: 45 });
      }
      if (url.pathname.endsWith('/cover')) {
        mediaAndCoverRequests.push('/cover');
        const respond = () => send({ cover_url: '/verified.svg', verified: true });
        if (ticket === '1' && !testPreparation && !testEconomy && !realHitmo && !sendFirstCover) {
          sendFirstCover = respond;
          return;
        }
        return respond();
      }
      if (url.pathname.endsWith('/prepare')) {
        if (!testPreparation) return send({});
        preparations.push(ticket);
        if (refusePreparation) {
          res.statusCode = 503;
          return send({});
        }
        const ready = () => send({ generation: 'prepared-' + ticket, ready_for_ms: 25000 });
        return delayPreparation ? setTimeout(ready, 1200) : ready();
      }
      attempts.push([ticket, retry]);
      if (testOriginal) {
        return send(attempts.length === 1
          ? { status: 'unavailable', yandex_url: 'https://music.yandex.ru/track/3' }
          : { status: 'ready', provider: 'hitmo', url: '/full.wav', duration: 45 });
      }
      if (testPreparation) {
        const used_prepared = prepared === 'prepared-' + ticket;
        preparedPlays.push([ticket, used_prepared]);
        const respond = () => send({ status: 'ready', provider: 'hitmo', url: '/' + ticket + '/full.wav',
          duration: 45, used_prepared });
        return racePlayback && ticket !== '4' ? setTimeout(respond, 900) : respond();
      }
      if (simulateExpired) refreshRequests.push(refresh);
      if (testDiagnostics) traceRequests.push(req.headers['x-playback-diagnostics']);
      if (realHitmo) {
        const index = Number(ticket) - 1;
        return send({ status: 'ready', provider: 'hitmo', url: mediaUrls[index],
          retry: 'hitmo', duration: hitmo[index][1] });
      }
      if (ticket === '3') {
        if (holdThird) return setTimeout(() => {
          send({ status: 'review' });
          thirdResponseSent = true;
        }, 650);
        return send({ status: 'review' });
      }
      const [provider, media, next] = retry === 'soundcloud' ? ['hitmo', '/full.wav', 'hitmo'] :
        retry === 'hitmo' ? ['soundcloud', '/full.wav', 'soundcloud'] :
        ticket === '2' ? ['hitmo', '/preview.wav', 'hitmo'] :
        ['soundcloud', '/broken.wav', 'soundcloud'];
      if (simulateExpired && refresh) {
        return send({ status: 'ready', provider: 'soundcloud', url: '/broken.wav', retry: 'soundcloud', duration: 45 });
      }
      return send({ status: 'ready', provider, url: media, retry: next, duration: 45,
        ...(testSource ? { playback_source: { provider, id: '123', review_ticket: 'fixture-review' } } : {}),
        ...(testMemory ? { confirmation: 'receipt-' + provider } : {}),
        can_refresh: simulateExpired && retry === null });
    }
    if ((testPreparation || testWave) && url.pathname.startsWith('/api/get_stream_url/')) {
      const id = url.pathname.split('/').at(-1);
      localLookups.push([id, url.searchParams.has('prepare')]);
      return send({ url: '/local-' + id + '/full.wav?expires=' + (Math.floor(Date.now() / 1000) + 60) });
    }
    if (url.pathname === '/api/search/external') {
      return send({ items: url.searchParams.get('provider') === 'yandex' ? tracks : [], next_page: null });
    }
    if (url.pathname === '/api/artist_catalog') {
      artistRequests.push([...url.searchParams]);
      if (testVisible) {
        const items = url.searchParams.get('artist') === 'GUF' ? guf : scriptonite;
        return send({ items, total: items.length, next_page: null });
      }
      if (testWave && url.searchParams.get('section') === 'tracks') {
        return send({ items: [{ ...tracks[0], local_track_id: 99, local_playable: false }], next_page: null });
      }
      return send({ items: tracks, next_page: null });
    }
    if (url.pathname === '/api/artist_albums/1' || url.pathname === '/api/artist_albums/2') {
      albumRequests.push(url.pathname);
      return send({ album: { title: 'Test Album', source: 'yandex_live', tracks: tracks.map(
        (external, index) => ({ ...external, external, disc: 1, position: index + 1 })) } });
    }
    send({ enabled: false, tracks: [], albums: [], items: [], playlists: [], next_offset: null, next_page: null });
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const root = 'http://127.0.0.1:' + server.address().port;
  let browser;
  try {
    browser = await puppeteer.launch({
      executablePath: process.env.BETA_TEST_BROWSER,
      args: ['--autoplay-policy=no-user-gesture-required'],
    });
    const page = await browser.newPage();
    if (testVisible) await page.setViewport({ width: 430, height: 900, isMobile: true, hasTouch: true });
    const preparationEvents = [];
    if (testPreparation) page.on('console', message => {
      if (message.text().includes('next_prepare_')) preparationEvents.push(message.text());
    });
    await page.setRequestInterception(true);
    page.on('request', request => (request.url().startsWith(root) || mediaUrls.includes(request.url()))
      ? request.continue() : request.abort());
    page.on('requestfailed', request => {
      if (request.url() === root + '/api/playback/external' && request.failure()?.errorText === 'net::ERR_ABORTED') {
        abortedRequests.push(request.headers()['x-playback-diagnostics']);
      }
    });
    await page.evaluateOnNewDocument(() => {
      const callbacks = new Map();
      const app = {
        initData: '', initDataUnsafe: {}, ready() {}, expand() {}, isActive: true,
        onEvent(name, callback) {
          if (!callbacks.has(name)) callbacks.set(name, []);
          callbacks.get(name).push(callback);
        },
      };
      window.Telegram = { WebApp: app };
      window.setTelegramActive = active => {
        app.isActive = active;
        for (const callback of callbacks.get(active ? 'activated' : 'deactivated') || []) callback();
      };
    });
    if (testHls) {
      await page.goto(root + '/fixture');
      const advertised = await page.$eval('#audio', audio => audio.canPlayType('application/vnd.apple.mpegurl'));
      nativeHls = await page.$eval('#audio', audio => Promise.race([
        audio.play().then(() => Math.abs(audio.duration - 45) < .1, () => false),
        new Promise(resolve => setTimeout(() => resolve(false), 3500)),
      ]));
      console.log('Audio HLS capability:', JSON.stringify(advertised), 'native fixture playback:', nativeHls);
      serveHls = nativeHls;
    }
    if (testHlsMse) {
      serveHls = true;
      await page.evaluateOnNewDocument(() => {
        const canPlayType = HTMLMediaElement.prototype.canPlayType;
        HTMLMediaElement.prototype.canPlayType = function (type) {
          return type === 'application/vnd.apple.mpegurl' ? '' : canPlayType.call(this, type);
        };
      });
    }
    await page.goto(root + (testDiagnostics || testPreparation || testWave ? '/?playback_diag=1' : ''), { waitUntil: 'domcontentloaded' });
    if (testVisible) {
      const row = id => '#artist-tracks-list [data-external-playback="' + id + '"]';
      const openArtist = async (name, id, first) => {
        await page.evaluate((artist, artistId) =>
          viewArtist(artist, { id: artistId, external: true }), name, id);
        await page.waitForSelector(row(first), { visible: true });
        await page.$eval(row(first), element => element.scrollIntoView({ block: 'start' }));
      };
      const waitUntil = async check => {
        const deadline = Date.now() + 12000;
        while (!check() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 40));
        assert.ok(check());
      };
      const play = async id => {
        const elapsed = await page.$eval(row(id) + ' .search-track-play', target => {
          window.visiblePlayStart = performance.now();
          target.click();
          return window.visiblePlayStart;
        });
        await page.waitForFunction(expected => {
          const audio = document.getElementById('audio-element');
          return displayedTrack?.playback_id === expected && !audio.paused && audio.currentTime > .1;
        }, {}, id);
        return Math.round(await page.evaluate(start => performance.now() - start, elapsed));
      };

      await openArtist('Скриптонит', '30', 's0');
      await waitUntil(() => visibleReady.has('s2') && visibleReady.has('s3'));
      assert.ok(visibleBatches.every(batch => batch.tickets.length <= 4 &&
        batch.tickets.every(id => id.startsWith('s'))));
      assert.deepEqual(visiblePlays, []);
      assert.deepEqual(mediaAndCoverRequests.filter(url => url.endsWith('.wav')), []);
      const prepared = [await play('s2'), await play('s3')];
      assert.deepEqual(visiblePlays, [{ ticket: 's2', warm: true }, { ticket: 's3', warm: true }]);
      await page.evaluate(() => visiblePreparation.enable(false));
      visibleReady.delete('s2');
      const cold = await play('s2');
      assert.equal(visiblePlays.at(-1).warm, false);
      visibleReady.add('s2');
      const warm = await play('s2');
      assert.equal(visiblePlays.at(-1).warm, true);

      await page.evaluate(() => visiblePreparation.enable(true));
      await openArtist('GUF', '20', 'g140');
      assert.equal(await page.$$eval('#artist-tracks-list [data-visible-preparation]', rows => rows.length), 284);
      await waitUntil(() => visibleBatches.some(batch => batch.tickets[0]?.startsWith('g')));
      const gufBatch = visibleBatches.find(batch => batch.tickets[0]?.startsWith('g'));
      assert.ok(gufBatch.tickets.length <= 4 && gufBatch.tickets.every(id => Number(id.slice(1)) >= 139),
        JSON.stringify({ gufBatch, view: await page.$eval(row('g140'), element => ({
          y: Math.round(element.getBoundingClientRect().top), scrollY, height: innerHeight,
        })) }));
      await page.evaluate(() => switchTab('profile'));
      await waitUntil(() => gufBatch.aborted);
      assert.equal(visibleBatches.filter(batch => batch.tickets[0]?.startsWith('g')).length, 1);
      await page.evaluate(() => {
        setTelegramActive(false);
        switchTab('search');
        document.querySelector('[data-external-playback="g220"]').scrollIntoView({ block: 'start' });
      });
      await new Promise(resolve => setTimeout(resolve, 4200));
      assert.equal(visibleBatches.filter(batch => batch.tickets[0]?.startsWith('g')).length, 1);
      await page.evaluate(() => setTelegramActive(true));
      await waitUntil(() => visibleBatches.some(batch => batch.tickets.includes('g220')));
      console.log('Viewport fixture, click to media position > 0.1s (ms)',
        { prepared, paired: { warm, cold }, guf: gufBatch.tickets });
      return;
    }
    if (testWave) {
      const waitForAudio = (key, previousRequest = -1) => page.waitForFunction((expected, previous) => {
        const audio = document.getElementById('audio-element');
        return startedPlaybackRequest === playbackRequest && playbackRequest > previous &&
          waveTrackKey(displayedTrack || {}) === expected && !audio.paused && audio.currentTime > .1;
      }, {}, key, previousRequest);
      const endTrack = () => page.evaluate(() => {
        const audio = document.getElementById('audio-element');
        audio.currentTime = audio.duration - .1;
      });
      if (testWaveRollout) {
        await page.evaluate(() => enableWavePreparation(true));
        const firstReady = await page.waitForFunction(() => waveWarmup?.selection?.tracks.find(
          track => catalogPreparation.state(track) === 'buffer_ready'), { timeout: 8000 }).catch(async error => {
          console.error(await page.evaluate(() => ({
            enabled: wavePreparationEnabled, expanded: catalogPreparation.expanded,
            hidden: document.hidden, isPlaying, queueSize: audioQueue.length,
            states: waveWarmup?.selection?.tracks.map(track => catalogPreparation.state(track)),
          })), { preparations: preparations.length, selections: waveExclusions.length });
          throw error;
        });
        const track = await firstReady.jsonValue();
        assert.equal(preparations.filter(ticket => ticket === track.playback_ticket).length, 1);
        await page.$eval('#wave-btn', button => button.click());
        await waitForAudio(track.playback_id);
        assert.equal(attempts.at(-1)[2], 'prepared-' + track.playback_ticket);
        await page.waitForFunction(() => playbackDiagnosticsRows.some(row => row.action === 'wave' &&
          row.events.filter(([stage, , detail]) =>
            stage === 'buffer_adoption' && detail[0] === 'buffer_used').length === 1));
        console.log('Catalog Wave reused its prepared generation and adopted its authorized buffer once.');
        return;
      }
      await page.evaluate(() => viewArtist('Example Artist', { id: '10', external: true }));
      assert.deepEqual(artistRequests.map(params => Object.fromEntries(params).section), ['tracks']);
      const artistPlay = '#artist-tracks-list [data-external-playback="' + tracks[0].playback_id + '"] .search-track-play';
      await page.waitForSelector(artistPlay);
      let timing = performance.now();
      await page.click(artistPlay);
      await waitForAudio(tracks[0].playback_id);
      console.log('After, artist playback position advancing (ms)', Math.round(performance.now() - timing));
      assert.equal(attempts.at(-1)[0], '1');
      assert.ok(!localLookups.some(([id]) => id === '99'));

      const artistPlaybackRequest = await page.evaluate(() => playbackRequest);
      timing = performance.now();
      await page.$eval('#wave-btn', button => button.click());
      await waitForAudio(tracks[0].playback_id, artistPlaybackRequest);
      console.log('After, first Wave playback position advancing (ms)', Math.round(performance.now() - timing));
      await page.waitForFunction(() => playbackDiagnosticsRows.some(row => row.action === 'wave' && row.outcome === 'started'));
      const waveTrace = await page.evaluate(() => playbackDiagnosticsRows.find(row => row.action === 'wave'));
      assert.equal(waveTrace.source, 'external');
      assert.ok(!JSON.stringify(waveTrace).includes(tracks[0].playback_id));
      assert.ok(waveTrace.events.some(([stage]) => stage === 'wave_api_response'));
      await page.waitForFunction(() => nextPreparation?.result?.generation === 'prepared-3');
      await page.evaluate(() => playNextTrack());
      await waitForAudio('21');
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      console.log('Fixture local selection within Wave (ms)', await page.evaluate(() =>
        playbackDiagnosticsRows.at(-1).events.filter(([name]) => name === 'playing' || name === 'position_advanced')));
      assert.ok(preparations.includes('3'));
      assert.deepEqual(attempts.filter(([ticket]) => ticket === '3'),
        [['3', null, 'prepared-3'], ['3', 'source-rejected', null]]);
      assert.deepEqual(listenRequests, []);
      await endTrack();
      await waitForAudio(tracks[1].playback_id);
      assert.equal(waveExclusions.length, 2);
      assert.deepEqual(new Set(waveExclusions[1].split(',')), new Set(['21', tracks[0].playback_id, tracks[2].playback_id]));
      assert.equal(await page.evaluate(() => audioQueue.filter(track => track.playback_ticket === '1').length), 1);
      await page.evaluate(() => {
        const audio = document.getElementById('audio-element');
        Object.defineProperty(audio, 'played', { configurable: true, value: { length: 1, start: () => 0, end: () => 31 } });
        reportTrackListen(audio, audio.duration);
        delete audio.played;
      });
      await endTrack();
      await page.waitForFunction(() => !isPlaying && document.body.textContent.includes('Пока нет следующих треков для Волны.'));
      assert.deepEqual(listenRequests, [{ ticket: '2' }]);

      await page.evaluate(() => {
        const failed = audioQueue.find(track => track.playback_ticket === '3');
        audioQueue = Array.from({ length: 6 }, (_, index) => ({ ...failed, wave_id: 'broken-' + index }));
        queueCollection = { kind: 'wave', queue: audioQueue };
        currentAudioIndex = 0;
        playCurrentTrack();
      });
      await page.waitForFunction(() => !isPlaying &&
        document.body.textContent.includes('Не удалось включить несколько треков подряд.'));
      assert.equal(await page.evaluate(() => currentAudioIndex), 4);
      assert.equal(attempts.filter(([ticket]) => ticket === '3').length, 12);
      assert.equal(waveExclusions.length, 3);
      slowWaveFailures = true;
      timing = performance.now();
      await page.evaluate(() => {
        currentAudioIndex = 0;
        queueCollection = { kind: 'wave', queue: audioQueue };
        playCurrentTrack();
      });
      await page.waitForFunction(() => !isPlaying &&
        playbackDiagnosticsRows.at(-1)?.outcome === 'wave_timeout', { timeout: 24000 });
      const elapsed = Math.round(performance.now() - timing);
      const skips = await page.evaluate(() => playbackDiagnosticsRows.at(-1).events.filter(([stage]) => stage === 'wave_skip'));
      assert.deepEqual(skips.map(([, , [reason]]) => reason), ['unavailable', 'unavailable', 'startup_budget']);
      assert.ok(elapsed >= 17500 && elapsed < 21000);
      console.log('After, slow failures (ms)', elapsed, JSON.stringify(skips));
      console.log('Edge: artist audio, first Wave Play, preparation, Next, provider retry, skip, ended, refill, deduplication, listen and skip limit.');
      return;
    }
    if (testEconomy) await page.waitForFunction(() => referralListening);
    await page.evaluate(() => {
      externalSearchEnabled = true;
      document.getElementById('search-input').value = 'Example Artist';
      searchMusic();
    });
    const first = '#search-results [data-external-playback="' + tracks[0].playback_id + '"] button';
    if (testRollout) {
      await page.$eval(first, button => button.scrollIntoView());
      await page.waitForFunction(selector => {
        const track = document.querySelector(selector)?.closest('[data-external-playback]')?.playbackTrack;
        return catalogPreparation.state(track) === 'url_ready';
      }, {}, first);
      await page.click(first);
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return !audio.paused && audio.currentTime > .1;
      });
      assert.deepEqual(preparedPlays, [[tracks[0].playback_ticket, true]]);
      console.log('Catalog rollout prepared a visible card and Play reused its generation with real media progress.');
      return;
    }
    await page.waitForSelector(first);
    await page.waitForSelector('#search-results [data-external-playback="' + tracks[1].playback_id + '"] button');
    if (testSource) {
      assert.equal(await page.$eval('#fp-source', button => button.hidden), true);
      await page.evaluate(() => { isAdmin = true; });
      await page.$eval(first, button => button.click());
      await page.waitForFunction(() => document.getElementById('fp-source').textContent.includes('Hitmo'));
      assert.deepEqual(attempts.slice(0, 2), [['1', null], ['1', 'soundcloud']]);
      await page.$eval('#fp-source', button => button.click());
      assert.match(await page.$eval('#ui-dialog-body', body => body.textContent), /Hitmo.*123/s);
      await page.evaluate(() => {
        const [exclude, review] = document.querySelectorAll('#ui-dialog-body button');
        review.click();
        exclude.click();
      });
      await page.waitForFunction(() => document.getElementById('fp-source').hidden);
      assert.deepEqual(sourceActions, [
        ['POST', '/api/admin/playback-source-review', { ticket: 'fixture-review' }],
        ['PUT', '/api/admin/playback-source-exclusions/hitmo/123', { excluded: true }],
      ]);
      console.log('Admin source label follows actual fallback; review and source exclusion submit exact IDs.');
      return;
    }
    if (testSuggestions) {
      const row = '#search-results [data-external-playback="' + tracks[1].playback_id + '"]';
      await page.$eval(row + ' [aria-label="Действия"]', button => button.click());
      await page.$eval('[aria-controls="censored-track-form"]', button => button.click());
      const form = '#censored-track-form';
      const url = 'https://soundcloud.com/artist/recording';
      await page.type(form + ' input', url);
      await page.$eval(form + ' [type="submit"]', button => button.click());
      await page.waitForFunction(selector =>
        document.querySelector(selector).textContent === 'Повторить', {}, form + ' [type="submit"]');
      await page.$eval(form + ' [type="submit"]', button => button.click());
      await page.waitForSelector(form + ' [data-contact-support]', { visible: true });
      await page.$eval(form + ' [data-contact-support]', button => button.click());
      await page.waitForFunction(selector =>
        document.querySelector(selector).textContent === 'Обращение отправлено в поддержку.', {},
        form + ' [role="status"]');
      assert.deepEqual(suggestions, [false, false, true].map(contact_support =>
        ({ ticket: '2', url, contact_support })));
      await page.evaluate(() => {
        window.oldSuggestion = suggestUncensoredTrack(new Event('submit', { cancelable: true }));
      });
      try {
        await page.evaluate(() => closeTrackSheet());
        const other = '#search-results [data-external-playback="' + tracks[0].playback_id + '"]';
        await page.$eval(other + ' [aria-label="Действия"]', button => button.click());
        await page.$eval('[aria-controls="censored-track-form"]', button => button.click());
        await page.type(form + ' input', url);
        await page.$eval(form + ' [type="submit"]', button => button.click());
        await page.waitForFunction(selector =>
          document.querySelector(selector).textContent === 'Повторить', {}, form + ' [type="submit"]');
        assert.deepEqual(suggestions.slice(3).map(item => item.ticket), ['2', '1']);
      } finally {
        finishOldSuggestion?.();
      }
      await page.evaluate(() => window.oldSuggestion);
      assert.equal(await page.$eval(form + ' [data-contact-support]', button => button.hidden), true);
      console.log('Track menu, exact card, retry, support and switching cards during submission passed.');
      return;
    }
    if (testHls) {
      if (testHlsMse) {
        await page.$eval(first, button => button.click());
        await page.waitForFunction(() => {
          const audio = document.getElementById('audio-element');
          return audio.currentSrc.startsWith('blob:') && Math.abs(audio.duration - 45) < .1 &&
            !audio.paused && audio.currentTime > .25;
        });
        assert.deepEqual(hlsAttempts.find(row => row[0] === 'play'), ['play', '1', true, null, false, null]);
        await page.evaluate(() => playNextTrack());
        await page.waitForFunction(() => !activeHlsPlayer &&
          document.getElementById('audio-element').currentSrc.endsWith('/full.wav'));
        console.log('HLS via Media Source, full duration and switching to ordinary audio passed.');
        return;
      }
      if (!nativeHls) {
        await page.$eval(first, button => button.click());
        await page.waitForFunction(() => document.getElementById('audio-element').currentTime > .25);
        const advertised = await page.$eval('#audio-element', audio => !!audio.canPlayType('application/vnd.apple.mpegurl'));
        assert.deepEqual(hlsAttempts[0], ['play', '1', advertised, null, false, null]);
        await page.evaluate(() => {
          closePlayer();
          const canPlayType = HTMLMediaElement.prototype.canPlayType;
          HTMLMediaElement.prototype.canPlayType = function (type) {
            return type === 'application/vnd.apple.mpegurl' ? 'maybe' : canPlayType.call(this, type);
          };
        });
        hlsAttempts.length = 0;
        serveHls = true;
      }
      await page.$eval(first, button => button.click());
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return audio.currentSrc.includes('/hls/') && Math.abs(audio.duration - 45) < .1 &&
          !audio.paused && audio.currentTime > .25;
      });
      await page.evaluate(() => togglePlay());
      assert.equal(await page.$eval('#audio-element', audio => audio.paused), true);
      await page.$eval('#audio-element', audio => { audio.currentTime = 31; });
      await page.evaluate(() => togglePlay());
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return !audio.seeking && !audio.paused && audio.currentTime > 31.25;
      });
      await page.waitForFunction(() => nextPreparation?.result?.generation === 'prepared-2');
      expireHls = true;
      await page.evaluate(() => playNextTrack());
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return audio.currentSrc.endsWith('/full.wav') && !audio.currentSrc.includes('/hls/') &&
          !audio.paused && audio.currentTime > .25;
      });
      assert.deepEqual(hlsAttempts.filter(row => row[0] === 'play').slice(0, 4), [
        ['play', '1', true, null, false, null],
        ['play', '2', true, null, false, 'prepared-2'],
        ['play', '2', true, 'expired', true, null],
        ['play', '2', true, 'refreshed', false, null],
      ]);
      assert.deepEqual(hlsAttempts.filter(row => row[0] === 'prepare' && row[1] === '2'),
        [['prepare', '2', true]]);
      console.log('HLS route:', nativeHls ? 'native AAC/fMP4' : 'emulated with WAV',
        'duration, pause, seek, Next, HTTP 403, refresh and fallback passed.');
      return;
    }
    if (testOriginal) {
      const row = '#search-results [data-external-playback="' + tracks[2].playback_id + '"]';
      const link = row + ' .external-playback-status a';
      await page.click(row + ' .track-main');
      await page.waitForSelector(link);
      assert.deepEqual(await page.$eval(link, node => [node.textContent, node.href]), [
        'Открыть в Яндекс Музыке', 'https://music.yandex.ru/track/3',
      ]);
      await page.click('#btn-play-pause');
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return audio.currentSrc.endsWith('/full.wav') && !audio.paused && audio.currentTime > .25;
      });
      assert.deepEqual(attempts, [['3', null], ['3', null]]);
      assert.equal(await page.$(link), null);
      console.log('Original link shown after temporary failure. Play succeeds on retry.');
      return;
    }
    if (testPreparation) {
      await page.evaluate(() => playlistImportPost('/preview', { url: 'https://music.yandex.ru/users/test/playlists/1' }));
      assert.deepEqual(preparations, []);
      assert.deepEqual(attempts, []);
    }
    if (!testPreparation && !testEconomy && !realHitmo) {
      for (let attempt = 0; !sendFirstCover && attempt < 30; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      assert.equal(typeof sendFirstCover, 'function', 'the card requests artwork before Play');
    }
    await page.click(first);
    if (realHitmo) {
      for (let index = 0; index < hitmo.length; index++) {
        if (index) await page.evaluate(() => playNextTrack());
        const duration = await page.waitForFunction(url => {
          const audio = document.getElementById('audio-element');
          return audio.currentSrc === url && !audio.paused && audio.currentTime > .4 && audio.duration;
        }, { timeout: 18000 }, mediaUrls[index]).then(value => value.jsonValue());
        assert.ok(Math.abs(duration - hitmo[index][1]) <= 3);
        await page.$eval('#audio-element', audio => { audio.currentTime = 40; });
        await page.waitForFunction(() => {
          const audio = document.getElementById('audio-element');
          return !audio.seeking && !audio.paused && audio.currentTime > 40.3;
        }, { timeout: 12000 });
        console.log('Hitmo native audio:', hitmo[index][0], 'duration:', duration, 'played after 40s');
      }
      return;
    }
    const playing = () => page.waitForFunction(() => {
      const audio = document.getElementById('audio-element');
      return audio.currentSrc.endsWith('/full.wav') && audio.duration === 45 && !audio.paused && audio.currentTime > .25;
    }, { timeout: 8000 });
    await playing().catch(async error => {
      console.error({ attempts, postPaths, mediaAndCoverRequests }, await page.evaluate(() => ({
        traces: playbackDiagnosticsRows,
        audio: document.getElementById('audio-element').currentSrc,
        statuses: Array.from(document.querySelectorAll('.external-playback-status'), item => item.textContent),
      })));
      throw error;
    });
    if (testMemory) {
      await page.waitForFunction(() => document.getElementById('audio-element').currentTime >= 3);
      assert.equal(confirmations.length, 3);
      assert.equal(confirmations[0].receipt, 'receipt-soundcloud');
      assert.match(confirmations[0].event, /^(media_error|network_error|timeout)$/);
      assert.deepEqual(confirmations.slice(1), [
        { receipt: 'receipt-hitmo', event: 'playing' },
        { receipt: 'receipt-hitmo', event: 'stable' },
      ]);
      console.log('External confirmation follows a real media start and sustained progress after provider fallback.');
      return;
    }
    if (testPreparation) {
      const prepared = () => page.waitForFunction(() => nextPreparation?.result?.generation);
      const playFirst = async () => {
        await page.$eval(first, button => button.click());
        await prepared();
      };
      await prepared();
      await page.waitForFunction(() => followingPreparation?.result?.generation === 'prepared-3');
      assert.deepEqual(preparations, ['2', '3']);
      assert.deepEqual([...new Set(mediaAndCoverRequests.filter(url => url.endsWith('.wav')))], ['/1/full.wav']);
      await page.evaluate(() => playNextTrack());
      assert.deepEqual(preparedPlays.at(-1), ['2', true]);
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.action === 'next' &&
        playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      const preparedEvents = await page.evaluate(() => playbackDiagnosticsRows.at(-1).events);
      assert.ok(preparedEvents.some(([name, , value]) => name === 'preparation_result' && value === 'used'));
      const printTiming = (label, events) => {
        const times = Object.fromEntries(events);
        assert.ok(times.position_advanced >= times.playing && times.playing >= times.link_received);
        console.log(label, { playing: times.playing, positionAdvanced: times.position_advanced,
          linkToPlaying: times.playing - times.link_received, linkToPosition: times.position_advanced - times.link_received });
      };
      printTiming('Fixture prepared external (ms)', preparedEvents);
      await page.waitForFunction(() => nextPreparation?.result?.generation === 'prepared-3');
      assert.deepEqual(preparations, ['2', '3'], 'carry the ready second slot into the next queue position');
      await page.evaluate(() => playNextTrack());
      assert.deepEqual(preparedPlays.at(-1), ['3', true]);

      await playFirst();
      await page.evaluate(() => { nextPreparation.expiresAt = Date.now() - 1; });
      await page.evaluate(() => playNextTrack());
      assert.deepEqual(preparedPlays.at(-1), ['2', false]);

      await playFirst();
      await page.waitForFunction(() => followingPreparation?.result);
      const secondPreparationCount = preparations.filter(ticket => ticket === '2').length;
      await page.evaluate(() => {
        nextPreparation.expiresAt = Date.now() - 1;
        document.getElementById('audio-element').currentTime = 38;
      });
      await prepared();
      await page.waitForFunction(() => nextPreparation?.expiresAt > Date.now());
      assert.equal(preparations.filter(ticket => ticket === '2').length, secondPreparationCount + 1);
      await page.$eval('#audio-element', audio => { audio.currentTime = 44.9; });
      await page.waitForFunction(() => displayedTrack?.playback_ticket === '2' &&
        playbackDiagnosticsRows.at(-1)?.action === 'next' &&
        playbackDiagnosticsRows.at(-1)?.outcome === 'started' &&
        document.getElementById('audio-element').currentSrc.includes('/2/full.wav'));
      assert.deepEqual(preparedPlays.at(-1), ['2', true]);
      printTiming('Fixture automatic handover (ms)', await page.evaluate(() => playbackDiagnosticsRows.at(-1).events));

      await playFirst();
      await page.evaluate(() => toggleShuffle());
      await prepared();
      const shuffledTicket = await page.evaluate(() => nextPreparation.track.playback_ticket);
      await page.evaluate(() => playNextTrack());
      assert.deepEqual(preparedPlays.at(-1), [shuffledTicket, true]);
      await page.evaluate(() => toggleShuffle());

      await playFirst();
      await page.evaluate(() => setCollectionMode('none', 'one'));
      const beforeRepeat = preparedPlays.length;
      await page.evaluate(() => playNextTrack(true));
      await playing();
      assert.equal(preparedPlays.length, beforeRepeat);
      assert.equal(await page.evaluate(() => nextPreparation), null);
      await page.evaluate(() => setCollectionMode('none'));

      await playFirst();
      await page.evaluate(() => {
        [audioQueue[1], audioQueue[2]] = [audioQueue[2], audioQueue[1]];
        return playNextTrack();
      });
      assert.deepEqual(preparedPlays.at(-1), ['3', false]);

      delayPreparation = true;
      const before = preparations.length;
      await page.$eval(first, button => button.click());
      await page.waitForFunction(() => nextPreparation && !nextPreparation.result &&
        document.getElementById('audio-element').currentTime > .6);
      assert.equal(preparations.length, before + 1);
      await page.evaluate(async () => {
        await playNextTrack();
        await playNextTrack();
        closePlayer();
      });
      assert.deepEqual(preparedPlays.slice(-2), [['2', false], ['3', false]]);
      await page.waitForFunction(() => !nextPreparation);

      delayPreparation = false;
      refusePreparation = true;
      await page.$eval(first, button => button.click());
      await page.waitForFunction(() => nextPreparation && !nextPreparation.timer &&
        !nextPreparation.controller && !followingPreparation?.controller && !nextPreparation.result);
      await page.evaluate(() => playNextTrack());
      assert.deepEqual(preparedPlays.at(-1), ['2', false]);
      await page.evaluate(() => playArtistQueue([11, 12].map(id => ({
        id, artist: 'Local Artist', title: 'Local Recording ' + id, duration: 45,
      })), 0));
      await page.waitForFunction(() => nextPreparation?.result?.url?.startsWith('/local-12/'));
      assert.ok(!mediaAndCoverRequests.includes('/local-12/full.wav'));
      await page.evaluate(() => playNextTrack());
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return audio.currentSrc.includes('/local-12/full.wav') && !audio.paused && audio.currentTime > .25;
      });
      assert.deepEqual(localLookups, [['11', false], ['12', true]]);
      printTiming('Fixture prepared local (ms)', await page.evaluate(() => playbackDiagnosticsRows.at(-1).events));

      racePlayback = true;
      const beforeRace = mediaAndCoverRequests.length;
      await page.evaluate(() => {
        closePlayer();
        const tracks = [1, 2, 3, 4].map(ticket => ({
          playback_ticket: String(ticket), title: 'Race ' + ticket, artist: 'Example Artist', duration: 45,
        }));
        for (const [index] of tracks.entries()) setTimeout(() => playArtistQueue(tracks, index), index * 200);
      });
      await page.waitForFunction(() => displayedTrack?.title === 'Race 4' &&
        document.getElementById('audio-element').currentTime > 1);
      assert.deepEqual(await page.evaluate(() => {
        const audio = document.getElementById('audio-element');
        return [audio.currentSrc.endsWith('/4/full.wav'), audio.paused, displayedTrack.title,
          document.getElementById('fp-title').textContent, audio.duration, currentAudioIndex];
      }), [true, false, 'Race 4', 'Race 4', 45, 3]);
      assert.deepEqual([...new Set(mediaAndCoverRequests.slice(beforeRace).filter(url => url.endsWith('.wav')))],
        ['/4/full.wav']);
      racePlayback = false;

      const beforeGesture = preparedPlays.length;
      await page.evaluate(() => {
        const audio = document.getElementById('audio-element');
        const play = audio.play;
        audio.play = function () {
          audio.play = play;
          return Promise.reject(new DOMException('Gesture required', 'NotAllowedError'));
        };
        playArtistQueue([{
          playback_ticket: '4', title: 'Gesture fixture', artist: 'Example Artist', duration: 45,
        }], 0);
      });
      await page.waitForFunction(() => displayedTrack?.title === 'Gesture fixture' && !isPlaying &&
        playbackDiagnosticsRows.at(-1)?.outcome === 'autoplay_denied');
      await page.click('#btn-play-pause');
      await playing();
      assert.equal(preparedPlays.length, beforeGesture + 1, 'a gesture retries the validated media without lookup');

      refusePreparation = false;
      await page.evaluate(() => {
        setCollectionMode('repeat');
        playArtistQueue(['1', '2'].map(ticket => ({
          playback_ticket: ticket, title: 'Loop ' + ticket, artist: 'Example Artist', duration: 45,
        })), 1);
      });
      await page.waitForFunction(() => nextPreparation?.result?.generation === 'prepared-1');
      await page.$eval('#audio-element', audio => { audio.currentTime = 44.9; });
      await page.waitForFunction(() => currentAudioIndex === 0 && displayedTrack?.title === 'Loop 1' &&
        document.getElementById('audio-element').currentSrc.includes('/1/full.wav'));
      assert.deepEqual(preparedPlays.at(-1), ['1', true]);
      await page.evaluate(() => playNextTrack());
      await playing();
      await page.evaluate(() => playPrevTrack());
      await page.waitForFunction(() => currentAudioIndex === 0 && displayedTrack?.title === 'Loop 1');
      await playing();
      await page.$eval('#audio-element', audio => { audio.currentTime = 5; });
      const beforeRestart = preparedPlays.length;
      await page.evaluate(() => playPrevTrack());
      await page.waitForFunction(() => document.getElementById('audio-element').currentTime < 1);
      assert.equal(preparedPlays.length, beforeRestart, 'Back at five seconds restarts the same stream');

      for (const stage of ['started', 'used', 'discarded']) {
        assert.ok(preparationEvents.some(message => message.includes('next_prepare_' + stage)));
      }
      console.log('Queue: two slots, carry, expiry, automatic handover, shuffle, repeat, reorder, pending Play, close and local files passed.');
      return;
    }
    if (testEconomy) {
      await page.$eval('#audio-element', audio => { audio.currentTime = 11; });
      await page.waitForFunction(() => document.getElementById('audio-element').currentTime >= 12);
      assert.deepEqual(listenRequests.map(entry => entry.body), [{ ticket: '1' }]);
      const deadline = Date.now() + 37000;
      while (listenRequests.length < 2 && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, 200));
      }
      assert.equal(listenRequests.length, 2);
      assert.deepEqual(listenRequests[1].body, { token: 'test-listen-token-for-recording' });
      assert.ok(listenRequests[1].at - listenRequests[0].at >= 29000);
      console.log('Referral listening through native playback: one start, seek skipped, one finish after playback.');
      return;
    }
    assert.deepEqual(attempts.slice(0, 2), [['1', null], ['1', 'soundcloud']]);
    sendFirstCover();
    await page.waitForFunction(() => {
      const audio = document.getElementById('audio-element');
      return document.getElementById('fp-cover').src.endsWith('/verified.svg') &&
        document.querySelector('#search-results [data-external-playback] img').src.endsWith('/verified.svg') &&
        !audio.paused && audio.currentTime > 1;
    }, { timeout: 8000 });
    if (!testDiagnostics) {
      const expectedAttempts = attempts.length;
      await page.evaluate(() => togglePlay());
      const pausedAt = await page.$eval('#audio-element', audio => {
        if (!audio.paused) throw new Error('Audio did not pause');
        return audio.currentTime;
      });
      await new Promise(resolve => setTimeout(resolve, 200));
      assert.equal(await page.$eval('#audio-element', audio => audio.currentTime), pausedAt);
      await page.evaluate(() => togglePlay());
      await page.waitForFunction(time => document.getElementById('audio-element').currentTime > time + .1,
        { timeout: 5000 }, pausedAt);
      await page.$eval('#audio-element', audio => { audio.currentTime = 31; });
      await page.waitForFunction(() => {
        const audio = document.getElementById('audio-element');
        return audio.currentSrc.endsWith('/full.wav') && audio.duration === 45 &&
          !audio.paused && !audio.seeking && audio.currentTime > 31.3;
      }, { timeout: 5000 });
      assert.equal(attempts.length, expectedAttempts);
      console.log('Pause, resume and playback after seeking beyond 30 seconds passed.');
    }
    const fullRequestIndex = mediaAndCoverRequests.indexOf('/full.wav');
    assert.ok(fullRequestIndex > mediaAndCoverRequests.indexOf('/cover'));
    await page.evaluate(() => playNextTrack());
    await playing();
    assert.deepEqual(attempts.slice(2, 4), [['2', null], ['2', 'hitmo']]);
    await page.evaluate(() => playNextTrack());
    await page.waitForFunction(() => document.querySelectorAll('.external-playback-status')[2]
      ?.textContent.includes('модератора'), { timeout: 5000 });
    await page.$eval(first, button => button.click());
    await playing();
    assert.deepEqual(attempts[5], ['1', null]);
    await page.evaluate(() => viewArtist('Example Artist'));
    const artistTrack = '#artist-tracks-list [data-external-playback="' + tracks[1].playback_id + '"] button';
    await page.waitForSelector(artistTrack);
    await page.$eval(artistTrack, button => button.click());
    await playing();
    assert.deepEqual(attempts.at(-1), ['2', 'hitmo']);
    await page.evaluate(() => openArtistAlbum(currentArtistView, '1', null, 'yandex_live'));
    const albumTrack = '#artist-album-content [data-external-playback="' + tracks[1].playback_id + '"] button';
    await page.waitForSelector(albumTrack);
    await page.$eval(albumTrack, button => button.click());
    await playing();
    assert.deepEqual(attempts.at(-1), ['2', 'hitmo']);
    assert.ok(await page.$eval('#soundcloud-playback', el => el.hidden));
    assert.deepEqual([...new Set(postPaths)].sort(),
      ['/api/playback/external', '/api/playback/external/cover', '/api/playback/external/prepare']);
    if (testDiagnostics) {
      const readTraces = () => page.evaluate(() => JSON.parse(JSON.stringify(playbackDiagnosticsRows)));
      const traces = await readTraces();
      assert.equal(traces[0].selection, 'first');
      assert.equal(traces[0].source, 'external');
      assert.deepEqual(traceRequests.slice(0, 2), [`${traces[0].id}.1`, `${traces[0].id}.2`]);
      assert.equal(traces[1].action, 'next');
      assert.ok(traces[1].events.some(([stage, , value]) =>
        stage === 'provider_fallback' && value[1] === 'duration_mismatch'));
      assert.ok(traces.some(trace => trace.action === 'play' && trace.selection === 'repeat'));

      holdThird = true;
      const third = '#search-results [data-external-playback="' + tracks[2].playback_id + '"] button';
      const beforeThird = attempts.length;
      await page.$eval(third, button => button.click());
      for (let attempt = 0; attempts.length === beforeThird && attempt < 30; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      assert.equal(attempts.length, beforeThird + 1);
      const supersededRequest = traceRequests.at(-1);
      await page.$eval(first, button => button.click());
      await playing();
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      for (let attempt = 0; !thirdResponseSent && attempt < 30; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      assert.equal(thirdResponseSent, true);
      assert.ok(abortedRequests.includes(supersededRequest));
      const recent = (await readTraces()).slice(-2);
      assert.equal(recent[0].outcome, 'superseded');
      assert.equal(recent[1].outcome, 'started');
      assert.notEqual(recent[0].id, recent[1].id);
      assert.ok(!recent[0].events.some(([stage]) => stage === 'external_api_response' || stage === 'playing'));
      assert.ok(recent[1].events.some(([stage]) => stage === 'loadedmetadata'));
      const times = Object.fromEntries(recent[1].events.map(([stage, ms]) => [stage, ms]));
      assert.ok(times.intent === 0 && times.select <= times.external_api_request);
      assert.ok(times.external_api_request <= times.external_api_headers && times.external_api_headers <= times.external_api_response);
      assert.ok(times.external_api_response <= times.link_received && times.link_received <= times.source_assigned);
      assert.ok(times.source_assigned <= times.play_call && times.play_call <= times.playing);
      assert.ok('loadeddata' in times && 'canplay' in times);
      assert.ok(times.position_advanced >= times.playing && times.playing >= times.loadedmetadata);
      console.log('Fixture external after rapid switch (ms)', times.playing, times.position_advanced);

      await page.evaluate(() => { togglePlay(); togglePlay(); });
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.action === 'resume' &&
        playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      assert.ok(!(await readTraces()).at(-1).events.some(([stage]) => stage === 'external_api_request'));
      await page.evaluate((pending, last) => {
        for (const selector of [pending, last, pending, last, pending, last]) {
          document.querySelector(selector).click();
        }
      }, third, first);
      await playing();
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      assert.ok((await readTraces()).slice(-6, -1).every(row => row.outcome === 'superseded'));
      await page.evaluate(() => { tg.initData = 'fixture-auth-private'; });
      simulateExpired = true;
      await page.$eval(first, button => button.click());
      await playing();
      assert.deepEqual(refreshRequests, [false, true, false]);
      await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.outcome === 'started');
      const recovered = (await readTraces()).at(-1);
      assert.ok(recovered.events.some(([stage]) => stage === 'stream_refresh'));
      for (let attempt = 0; !uploadedTraces.length && attempt < 30; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 50));
      }
      const uploaded = uploadedTraces.find(({ body }) => JSON.parse(body).id === recovered.id);
      assert.ok(uploaded);
      assert.equal(uploaded.auth, 'TWA fixture-auth-private');
      assert.deepEqual(JSON.parse(uploaded.body), recovered);
      assert.ok(!uploaded.body.includes('fixture-auth-private') && !uploaded.body.includes('/full.wav'));
      console.log('Playback diagnostics: matching request IDs, fallback, Next, Play again, network abort, rapid selection, resume and one refresh.');
    }
    if (!testDiagnostics) {
      await page.$eval(first, button => button.click());
      await page.evaluate(() => openPlayingTrackPage(false));
      const credits = await page.$$eval('#ui-dialog-body button', buttons => buttons.map(button => button.textContent));
      assert.deepEqual(credits, ['Баста', 'Гуф']);
      await page.click('#ui-dialog-body button:nth-child(2)');
      await page.waitForFunction(() => currentArtistView?.artistId === '20' && currentArtistView.trackRequest === null);
      assert.ok(artistRequests.some(params => new Map(params).get('artist_id') === '20'));
      await page.evaluate(() => openPlayingTrackPage(true));
      assert.equal(albumRequests.at(-1), '/api/artist_albums/1');
      await page.evaluate(async () => {
        playNextTrack();
        await openPlayingTrackPage(true);
        await openPlayingTrackPage(false);
      });
      assert.equal(albumRequests.at(-1), '/api/artist_albums/2');
      assert.ok(artistRequests.some(params => new Map(params).get('artist_id') === '30'));
      await page.evaluate(async () => {
        playNextTrack();
        await openPlayingTrackPage(false);
      });
      assert.ok(artistRequests.some(params => {
        const query = new Map(params);
        return query.get('artist') === 'GUF' && !query.get('artist_id');
      }));
    }
    console.log('Native HTMLAudio: rejected unavailable source and 12s preview, played 45s stream, updated artwork, advanced queue, repeated Play, showed review. No mutation requests outside playback.');
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
    if (hlsDirectory) fs.rmSync(hlsDirectory, { recursive: true, force: true });
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
