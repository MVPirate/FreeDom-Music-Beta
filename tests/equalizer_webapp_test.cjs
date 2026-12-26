// Set NODE_PATH to the directory containing puppeteer-core and BETA_TEST_BROWSER to Chromium.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const puppeteer = require('puppeteer-core');

function makeTone() {
  const sampleRate = 48000;
  const size = sampleRate * 12 * 2;
  const wav = Buffer.alloc(44 + size);
  wav.write('RIFF', 0);
  wav.writeUInt32LE(36 + size, 4);
  wav.write('WAVEfmt ', 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(sampleRate, 24);
  wav.writeUInt32LE(sampleRate * 2, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write('data', 36);
  wav.writeUInt32LE(size, 40);
  for (let offset = 0; offset < size; offset += 2) {
    wav.writeInt16LE(Math.round(1800 * Math.sin(2 * Math.PI * 60 * offset / (sampleRate * 2))), 44 + offset);
  }
  return wav;
}

async function main() {
  const html = fs.readFileSync(path.resolve(__dirname, '../frontend/index.html'));
  const wav = makeTone();
  const traceRequests = [];
  const server = http.createServer((request, response) => {
    if (request.url === '/') {
      response.setHeader('content-type', 'text/html; charset=utf-8');
      return response.end(html);
    }
    if (request.url.startsWith('/api/stream/2/equalized')) {
      response.statusCode = 503;
      return response.end();
    }
    if (/^\/api\/stream\/\d+/.test(request.url)) {
      response.setHeader('content-type', 'audio/wav');
      response.setHeader('accept-ranges', 'bytes');
      const start = Number(request.headers.range?.match(/^bytes=(\d+)-/)?.[1] || 0);
      if (request.headers.range) {
        response.statusCode = 206;
        response.setHeader('content-range', `bytes ${start}-${wav.length - 1}/${wav.length}`);
      }
      response.setHeader('content-length', wav.length - start);
      return response.end(wav.subarray(start));
    }
    response.end(JSON.stringify({ enabled: false, tracks: [], playlists: [], items: [] }));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  const root = `http://127.0.0.1:${server.address().port}`;
  let browser;
  try {
    browser = await puppeteer.launch({ executablePath: process.env.BETA_TEST_BROWSER });
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    await page.setRequestInterception(true);
    page.on('request', request => {
      if (!request.url().startsWith(root)) return request.abort();
      const url = new URL(request.url());
      const trace = url.searchParams.get('playback_diag');
      if (trace) traceRequests.push([url.pathname, trace]);
      return request.continue();
    });
    await page.evaluateOnNewDocument(() => {
      window.Telegram = { WebApp: new Proxy({ initData: '', initDataUnsafe: {} }, {
        get: (target, key) => key in target ? target[key] : () => {},
      }) };
    });
    await page.setViewport({ width: 1280, height: 800 });
    await page.goto(root, { waitUntil: 'domcontentloaded' });
    await page.evaluate(() => openFullPlayer());
    await page.waitForSelector('.fp-eq-desktop', { visible: true });
    await page.evaluate(() => Promise.all(document.getElementById('full-player').getAnimations().map(animation => animation.finished)));
    await page.click('.fp-eq-desktop');
    await page.waitForSelector('#eq-dialog[open]');
    assert.equal(await page.$eval('#eq-enabled', element => element.checked), false);
    await page.click('#eq-enabled');
    await page.evaluate(async () => {
      const expires = Math.floor(Date.now() / 1000) + 3600;
      audioQueue = [1, 2].map(id => ({
        id, title: 'Test tone', artist: 'Fixture', stream_url: `/api/stream/${id}?expires=${expires}`,
      }));
      currentAudioIndex = 0;
      await playCurrentTrack();
    });
    await page.waitForFunction(() => eqGraph && eqGraph.audio.currentTime > 0);
    await page.evaluate(() => {
      window.testGraph = eqGraph;
      window.testAnalyser = eqContext.createAnalyser();
      eqGraph.dry.connect(testAnalyser);
      eqGraph.wet.connect(testAnalyser);
    });
    const measure = () => page.evaluate(async () => {
      await new Promise(resolve => setTimeout(resolve, 220));
      const signal = new Float32Array(testAnalyser.fftSize);
      testAnalyser.getFloatTimeDomainData(signal);
      return Math.sqrt(signal.reduce((sum, sample) => sum + sample ** 2, 0) / signal.length);
    });
    const flat = await measure();
    assert.ok(flat > 0.02);
    await page.select('#eq-preset', 'bass');
    assert.ok(await measure() > flat * 1.4);
    await page.click('#eq-enabled');
    assert.ok(Math.abs((await measure()) / flat - 1) < 0.08);
    await page.evaluate(() => changeVolume(0.5));
    assert.ok(Math.abs((await measure()) / flat - 0.5) < 0.08);
    await page.evaluate(() => toggleMute());
    assert.ok(await measure() < 0.001);
    await page.evaluate(() => toggleMute());
    await page.click('#eq-enabled');
    await page.focus('#eq-bands input:nth-of-type(1)');
    await page.keyboard.press('ArrowUp');
    assert.equal(await page.$eval('#eq-bands input', element => element.value), '1');
    await page.focus('.eq-band:nth-child(2) input');
    await page.keyboard.press('ArrowUp');
    assert.equal(await page.$eval('#eq-preset', element => element.value), 'custom');
    await page.select('#eq-preset', 'vocal');
    await page.select('#eq-preset', 'custom');
    assert.equal(await page.$eval('.eq-band:nth-child(2) input', element => element.value), '7');
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.activeElement.matches('.fp-eq-desktop'));
    await page.evaluate(() => seekAudio(4));
    await page.waitForFunction(() => eqGraph.audio.currentTime >= 4);
    await page.click('#fp-btn-play-pause');
    assert.equal(await page.evaluate(() => eqGraph.audio.paused), true);
    await page.click('#fp-btn-play-pause');
    await page.waitForFunction(() => !eqGraph.audio.paused);
    await page.evaluate(() => playNextTrack());
    await page.waitForFunction(() => currentAudioIndex === 1 && eqGraph.audio.currentSrc.includes('/2?'));
    await page.evaluate(() => playPrevTrack());
    await page.waitForFunction(() => currentAudioIndex === 0 && eqGraph.audio.currentSrc.includes('/1?'));
    await page.evaluate(() => { setCollectionMode('stop', 'one'); seekAudio(11.9); });
    await page.waitForFunction(() => currentAudioIndex === 0 && eqGraph.audio.currentTime < 2);
    assert.equal(await page.evaluate(() => eqGraph === testGraph), true);
    await page.evaluate(() => eqContext.close());
    await page.waitForFunction(() => eqError && !document.getElementById('audio-element').paused);
    assert.equal(await page.evaluate(() => document.querySelectorAll('#audio-element').length), 1);
    await page.setViewport({ width: 390, height: 844, isMobile: true, hasTouch: true });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.evaluate(() => openFullPlayer());
    await page.waitForSelector('.fp-eq-mobile', { visible: true });
    await page.evaluate(() => Promise.all(document.getElementById('full-player').getAnimations().map(animation => animation.finished)));
    await page.tap('.fp-eq-mobile');
    await page.waitForSelector('#eq-dialog[open]');
    assert.equal(await page.$eval('#eq-preset', element => element.value), 'custom');
    assert.ok(await page.$eval('.eq-scroll', element => element.scrollWidth === element.clientWidth));
    await page.setViewport({ width: 320, height: 700, isMobile: true, hasTouch: true });
    assert.ok(await page.$eval('.eq-scroll', element => element.scrollWidth > element.clientWidth));
    const level = await page.$('#eq-bands input');
    const bounds = await level.boundingBox();
    const x = bounds.x + bounds.width / 2;
    await page.touchscreen.touchStart(x, bounds.y + bounds.height / 2);
    await page.touchscreen.touchMove(x, bounds.y + 12);
    await page.touchscreen.touchEnd();
    assert.ok(Number(await level.evaluate(element => element.value)) > 1);
    await page.tap('.eq-close');
    await page.evaluate(() => { closeFullPlayer(); switchTab('profile'); openSettings(); });
    await page.waitForSelector('.eq-settings-entry', { visible: true });
    await page.evaluate(() => Promise.all(document.getElementById('settings-modal').getAnimations().map(animation => animation.finished)));
    await page.tap('.eq-settings-entry');
    assert.equal(await page.$eval('.eq-band:nth-child(2) input', element => element.value), '7');
    await page.tap('#eq-reset');
    assert.ok(await page.$$eval('#eq-bands input', elements => elements.every(element => element.value === '0')));
    await page.tap('.eq-close');
    assert.equal(await page.$eval('#settings-modal', element => element.classList.contains('show')), true);
    await page.evaluateOnNewDocument(() => {
      Object.defineProperty(navigator, 'userAgent', { value: 'Mozilla/5.0 (iPhone)' });
      window.Telegram.WebApp.initDataUnsafe.start_param = 'playback_diag';
      Object.defineProperty(navigator, 'audioSession', { value: { type: 'auto' } });
      localStorage.setItem('freedom-equalizer-v1', JSON.stringify({ enabled: true, preset: 'dance' }));
      const session = navigator.mediaSession;
      const setActionHandler = session.setActionHandler.bind(session);
      window.testMediaActions = {};
      session.setActionHandler = (name, handler) => {
        setActionHandler(name, handler);
        window.testMediaActions[name] = handler;
      };
    });
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.evaluate(async () => {
      const expires = Math.floor(Date.now() / 1000) + 3600;
      audioQueue = [1, 2].map(id => ({
        id, title: 'Track ' + id, artist: 'Fixture', stream_url: '/api/stream/' + id + '?expires=' + expires,
      }));
      await playCurrentTrack();
    });
    await page.waitForFunction(() => document.getElementById('audio-element').currentTime > 0);
    const processed = await page.$eval('#audio-element', audio => audio.currentSrc);
    assert.equal(new URL(processed).pathname, '/api/stream/1/equalized');
    assert.equal(new URL(processed).searchParams.get('eq'), '0,4,2,0,-2,-1,1,3,2,1,1');
    assert.ok(await page.evaluate(() => !eqGraph && navigator.audioSession.type === 'playback'));
    await page.waitForFunction(() => playbackDiagnosticsRows[0]?.outcome === 'started');
    const firstTrace = await page.evaluate(() => playbackDiagnosticsRows[0]);
    assert.equal(firstTrace.source, 'local');
    assert.ok(firstTrace.events.some(([stage, , path]) => stage === 'media' && path === 'ios_server_eq'));
    assert.ok(traceRequests.some(([path, id]) => path === '/api/stream/1/equalized' && id === `${firstTrace.id}.1`));
    await page.evaluate(() => seekAudio(4));
    await page.waitForFunction(() => document.getElementById('audio-element').currentTime >= 4 &&
      !document.getElementById('audio-element').seeking);
    for (let attempt = 0; attempt < 3; attempt++) {
      await page.evaluate(() => togglePlay());
      await page.waitForFunction(() => document.getElementById('audio-element').paused);
      await page.evaluate(() => togglePlay());
      await page.waitForFunction(() => !document.getElementById('audio-element').paused);
      assert.equal(await page.evaluate(() => currentAudioIndex), 0);
    }
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')));
    const position = await page.$eval('#audio-element', audio => audio.currentTime);
    await page.waitForFunction(time => document.getElementById('audio-element').currentTime > time + 0.15, {}, position);
    await page.evaluate(() => window.dispatchEvent(new Event('pageshow')));
    assert.equal(await page.$eval('#audio-element', audio => audio.currentSrc), processed);
    assert.equal(await page.$eval('#audio-element', audio => audio.muted), false);
    await page.evaluate(() => { eqState.preset = 'bass'; applyCurrentStreamEqualizer(); });
    await page.waitForFunction(() => {
      const audio = document.getElementById('audio-element');
      return audio.currentSrc && new URL(audio.currentSrc).searchParams.get('eq')?.startsWith('0,6,4,') &&
        audio.currentTime >= 4 && !audio.seeking && !audio.paused;
    });
    await page.evaluate(() => window.testMediaActions.pause());
    await page.waitForFunction(() => document.getElementById('audio-element').paused &&
      navigator.mediaSession.playbackState === 'paused');
    await page.evaluate(() => window.testMediaActions.play());
    await page.waitForFunction(() => !document.getElementById('audio-element').paused);
    await page.evaluate(() => window.testMediaActions.nexttrack());
    await page.waitForFunction(() => navigator.mediaSession.metadata.title === 'Track 2' &&
      document.getElementById('audio-element').currentTime > 0);
    assert.equal(await page.$eval('#audio-element', audio => audio.dataset.eqPlayback), 'fallback');
    assert.match(await page.$eval('#eq-status', status => status.textContent), /обычный звук/);
    await page.waitForFunction(() => playbackDiagnosticsRows.at(-1)?.action === 'next' &&
      playbackDiagnosticsRows.at(-1)?.outcome === 'started');
    const fallbackTrace = await page.evaluate(() => playbackDiagnosticsRows.at(-1));
    assert.ok(fallbackTrace.events.some(([stage]) => stage === 'eq_fallback'));
    assert.ok(traceRequests.some(([path, id]) => path === '/api/stream/2/equalized' && id === `${fallbackTrace.id}.1`));
    assert.ok(traceRequests.some(([path, id]) => path === '/api/stream/2' && id === `${fallbackTrace.id}.2`));
    console.log('iOS emulation: saved equalizer preset and system media actions passed.');
    console.log('Equalizer UI, persistence, audio gain, transport, and native fallback passed.');
  } finally {
    await browser?.close();
    server.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
