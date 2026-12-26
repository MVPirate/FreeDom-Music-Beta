const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const puppeteer = require('puppeteer-core');

const html = fs.readFileSync('frontend/index.html');
const pcm = Buffer.alloc(44 + 8000 * 8, 128);
pcm.write('RIFF', 0);
pcm.writeUInt32LE(pcm.length - 8, 4);
pcm.write('WAVEfmt ', 8);
pcm.writeUInt32LE(16, 16);
pcm.writeUInt16LE(1, 20);
pcm.writeUInt16LE(1, 22);
pcm.writeUInt32LE(8000, 24);
pcm.writeUInt32LE(8000, 28);
pcm.writeUInt16LE(1, 32);
pcm.writeUInt16LE(8, 34);
pcm.write('data', 36);
pcm.writeUInt32LE(pcm.length - 44, 40);
const empty = {
  period: 900, as_of: 1730000000, coverage_seconds: 900, truncated: false, buffer_count: 0,
  totals: { attempts: 0, success_percent: null, duration: null, errors: 0, cancelled: 0, incomplete: 0,
    threshold_percent: {} },
  groups: { source: {}, provider: {}, client: {}, selection: {}, mode: {}, preparation: {} },
  timings: {}, cache: {}, alerts: [], slow: [],
  preparation: { visible: { prepared: 0, used: 0, cancelled: 0, active_batches: 0 },
    queue: { ready: 0, used: 0, cancelled: 0 }, background: { running: 0, queued: 0 } },
  audio_cache: { enabled: false, free_bytes: 9 * 1024 ** 3 },
};
const sample = {
  ...empty,
  preparation: { ...empty.preparation, resolution_queue: { active: 2, queued: 3, clients: 5 } },
  cache: { memory_known: 3, memory_unknown: 1, queue_deadline: 1, provider_429: 2 },
  totals: { ...empty.totals, attempts: 2, success_percent: 100, cancelled: 1,
    duration: { n: 1, median: 8100, p95: 8100, p99: null, mean: 8100 },
    threshold_percent: { within_500: 0, over_3000: 100 } },
  groups: {
    ...empty.groups,
    source: { hitmo: { attempts: 1, success_percent: 100, duration: { n: 1, median: 8100, p95: 8100 } } },
  },
  slow: [{ sample: 1, at: 1730000000, start_ms: 8100, source: 'hitmo', provider: 'hitmo',
    client: 'ios', recording: { title: '<img src=x onerror=alert(1)>', artist: 'Очень'.repeat(30) },
    cache: { miss: 1 }, requests: [{ part: 1, route: 'external', steps: [['api_client', 7000], ['ffprobe', 320]] }],
    client_steps: { playing: 8100, position_advanced: 8420 } }],
};

async function main() {
  const periods = [];
  const reports = [];
  const waveTitles = ['Колизей', 'Дом с привидениями', 'Ночевал', 'ПК'];
  const server = http.createServer(async (req, res) => {
    const url = new URL(req.url, 'http://localhost');
    if (url.pathname === '/') {
      res.setHeader('content-type', 'text/html; charset=utf-8');
      return res.end(html);
    }
    if (url.pathname === '/fixture.wav') {
      res.setHeader('content-type', 'audio/wav');
      return res.end(pcm);
    }
    res.setHeader('content-type', 'application/json');
    if (url.pathname === '/api/admin/playback-speed') {
      const period = Number(url.searchParams.get('period'));
      periods.push(period);
      return res.end(JSON.stringify(period === 900 ? empty : { ...sample, period }));
    }
    if (url.pathname === '/api/playback/diagnostics') {
      let body = '';
      for await (const chunk of req) body += chunk;
      reports.push(JSON.parse(body));
      res.statusCode = 204;
      return res.end();
    }
    if (url.pathname === '/api/playback/external') {
      return res.end(JSON.stringify({ status: 'ready', provider: 'hitmo',
        format: 'mp3', duration: 8, url: '/fixture.wav' }));
    }
    if (url.pathname === '/api/wave' && !url.searchParams.has('exclude')) {
      return res.end(JSON.stringify({ tracks: waveTitles.map((title, index) => ({
        id: 300 + index, wave_id: 300 + index, playback_ticket: String(300 + index),
        title, artist: 'Wave fixture', duration: 8,
      })) }));
    }
    return res.end('{"enabled":false,"tracks":[],"items":[],"playlists":[]}');
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const root = 'http://127.0.0.1:' + server.address().port;
  let browser;
  try {
    browser = await puppeteer.launch({ executablePath: process.env.BETA_TEST_BROWSER,
      args: ['--autoplay-policy=no-user-gesture-required'] });
    const page = await browser.newPage();
    await page.setViewport({ width: 320, height: 780, isMobile: true, hasTouch: true });
    await page.setRequestInterception(true);
    page.on('request', request => request.url().startsWith(root) ? request.continue() : request.abort());
    await page.evaluateOnNewDocument(() => {
      window.Telegram = { WebApp: { initData: 'fixture', initDataUnsafe: {},
        platform: 'ios', ready() {}, expand() {}, onEvent() {} } };
    });
    await page.goto(root, { waitUntil: 'domcontentloaded' });
    await page.evaluate(async () => {
      isAdmin = true;
      switchTab('admin');
      const trace = startPlaybackTrace({ id: 9 }, 'play');
      const audio = document.getElementById('audio-element');
      audio.src = '/fixture.wav';
      tracePlayback(trace, 'source_assigned');
      observePlaybackMedia(trace, audio, 'local_file');
      tracePlayback(trace, 'play_call');
      await audio.play();
    });
    assert.equal(await page.$eval('#playback-diagnostics', panel => panel.hidden), true);
    assert.deepEqual(periods, []);
    await page.waitForFunction(() => document.getElementById('tab-admin').classList.contains('active'));
    await page.click('#admin-playback-speed > summary');
    await page.waitForFunction(() => document.getElementById('admin-playback-data').textContent.includes('запусков пока нет'));
    assert.deepEqual(periods, [900]);
    assert.deepEqual(await page.$$eval('#admin-playback-period option', options => options.map(o => Number(o.value))),
      [300, 900, 3600, 86400]);
    await page.select('#admin-playback-period', '86400');
    await page.waitForFunction(() => document.getElementById('admin-playback-data').textContent.includes('8,1 с'));
    await page.click('[data-speed-detail="slow"] > summary');
    await page.click('[data-speed-detail="slow-1"] > summary');
    await page.click('[data-speed-detail="metrics"] > summary');
    assert.match(await page.$eval('[data-speed-detail="slow-1"]', node => node.innerText), /iOS.*Кеш · промах/);
    assert.match(await page.$eval('[data-speed-detail="slow-1"]', node => node.innerText),
      /Проверка формата и длительности\s+320 мс/);
    assert.match(await page.$eval('[data-speed-detail="metrics"]', node => node.innerText), /Нужно 100 замеров/);
    assert.equal(await page.$$eval('#admin-playback-data img', nodes => nodes.length), 0);
    for (const width of [320, 390, 430]) {
      await page.setViewport({ width, height: 780, isMobile: true, hasTouch: true });
      const overflow = await page.$eval('#admin-playback-speed', panel => panel.scrollWidth - panel.clientWidth);
      assert.ok(overflow <= 1, `Horizontal overflow at ${width}px: ${overflow}px`);
    }
    await page.evaluate(() => {
      playbackSpeedPanel.open = false;
      updatePlaybackSpeedPolling();
      if (playbackSpeedRequest !== null) throw new Error('Pending admin request after closing');
    });
    assert.deepEqual(periods, [900, 86400]);
    await page.waitForFunction(() => Boolean(stopBufferObservation));
    await page.evaluate(async () => {
      const audio = document.getElementById('audio-element');
      audio.dispatchEvent(new Event('stalled'));
      audio.dispatchEvent(new Event('waiting'));
      audio.dispatchEvent(new Event('waiting'));
      await new Promise(resolve => setTimeout(resolve, 50));
      audio.dispatchEvent(new Event('playing'));
    });
    for (let attempt = 0; reports.length < 2 && attempt < 30; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 100));
    }
    const [launch, buffer] = reports;
    assert.deepEqual([launch.platform, launch.track_id, launch.outcome], ['ios', 9, 'started']);
    assert.deepEqual(reports.slice(1).map(row => [row.action, row.outcome]), [['buffer', 'buffered']]);
    assert.ok(buffer.ms >= 50);
    console.log('Local WAV playing and position advancement (ms):',
      launch.events.filter(event => ['playing', 'position_advanced'].includes(event[0])));
    console.log('Monitoring renders at 320/390/430 px, empty and nested views, all periods, escaped text, and ordinary-session telemetry.');

    // Replay the owner's order with synthetic audio and virtual artist queues.
    const guf = ['Чекист', 'Туман', 'Молча', 'Только сегодня', 'Константин', 'Как сам'];
    const scriptonite = ['Ламбада', 'Космос'];
    const timings = [];
    async function play(artist, titles, offset, index) {
      const previous = await page.evaluate(({ artist, titles, offset, index }) => {
        const previous = playbackDiagnosticsRows.length;
        const external = new Set(['Чекист', 'Константин', 'Ламбада', 'Космос']);
        const tracks = titles.map((title, position) => ({
          id: offset + position, title, artist, duration: 8,
          ...(external.has(title) ? { playback_ticket: String(offset + position) } :
            { stream_url: '/fixture.wav?expires=' + (Math.floor(Date.now() / 1000) + 3600) }),
        }));
        playArtistQueue(tracks, index);
        return previous;
      }, { artist, titles, offset, index });
      await page.waitForFunction(previous =>
        playbackDiagnosticsRows[previous]?.outcome === 'started', { timeout: 10000 }, previous);
      const events = await page.evaluate(previous =>
        Object.fromEntries(playbackDiagnosticsRows[previous].events), previous);
      assert.ok(events.position_advanced >= events.playing && events.playing >= events.link_received);
      timings.push([titles[index], events.playing, events.position_advanced]);
    }
    await page.goto(root + '/?playback_diag=1', { waitUntil: 'domcontentloaded' });
    await page.evaluate(() => { isAdmin = true; switchTab('search'); });
    for (let index = 0; index < 5; index++) await play('GUF', guf, 100, index);
    await page.evaluate(() => { openFullPlayer(); seekAudio(4); });
    await page.waitForFunction(() => document.getElementById('audio-element').currentTime >= 4);
    await play('GUF', guf, 100, 5);
    await play('Скриптонит', scriptonite, 200, 0);
    await page.evaluate(() => switchTab('admin'));
    await page.waitForFunction(() => document.getElementById('tab-admin').classList.contains('active'));
    await page.evaluate(() => switchTab('search'));
    await play('Скриптонит', scriptonite, 200, 1);
    console.log('Acceptance fixtures (title, playing ms, position advanced ms):', timings);

    await play('GUF', guf, 100, 1);
    await play('GUF', ['Спонсор твоих проблем'], 250, 0);
    await page.evaluate(() => switchTab('admin'));
    await page.waitForFunction(() => document.getElementById('tab-admin').classList.contains('active'));
    await page.evaluate(() => switchTab('search'));
    await play('GUF', guf, 100, 0);
    await play('GUF', ['Ураган'], 251, 0);
    const previous = await page.evaluate(() => playbackDiagnosticsRows.length);
    await page.evaluate(() => { void startWave(); });
    for (let index = 0; index < waveTitles.length; index++) {
      await page.waitForFunction(previous =>
        playbackDiagnosticsRows[previous]?.outcome === 'started', { timeout: 10000 }, previous + index);
      assert.equal(await page.evaluate(() => displayedTrack.title), waveTitles[index]);
      if (index + 1 < waveTitles.length) await page.evaluate(() => { void playNextTrack(); });
    }
    console.log('Second acceptance fixture: GUF, admin, repeat, Wave and next tracks passed.');
  } finally {
    await browser?.close();
    server.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
