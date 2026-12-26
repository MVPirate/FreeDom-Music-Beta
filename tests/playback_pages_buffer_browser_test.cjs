const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const puppeteer = require('puppeteer-core');

const wav = Buffer.alloc(44 + 8000 * 2 * 2);
wav.write('RIFF');
wav.writeUInt32LE(wav.length - 8, 4);
wav.write('WAVEfmt ', 8);
wav.writeUInt32LE(16, 16);
wav.writeUInt16LE(1, 20);
wav.writeUInt16LE(1, 22);
wav.writeUInt32LE(8000, 24);
wav.writeUInt32LE(16000, 28);
wav.writeUInt16LE(2, 32);
wav.writeUInt16LE(16, 34);
wav.write('data', 36);
wav.writeUInt32LE(wav.length - 44, 40);
for (let offset = 44; offset < wav.length; offset += 2) {
  wav.writeInt16LE(Math.round(600 * Math.sin(offset * 0.17)), offset);
}
const scripts = ['playback-preparation.js', 'playback-card-preparation.js', 'playback-audio-buffer.js'];
const server = http.createServer((req, res) => {
  const name = req.url.slice(1);
  if (scripts.includes(name)) {
    res.setHeader('content-type', 'text/javascript');
    return res.end(fs.readFileSync(path.join(__dirname, '../frontend', name)));
  }
  if (name.startsWith('fixture.wav')) {
    res.setHeader('content-type', 'audio/wav');
    res.setHeader('content-length', wav.length);
    return res.end(wav);
  }
  res.setHeader('content-type', 'text/html');
  res.end('<audio id="player"></audio>' +
    '<main style="position:relative; height:98vh; overflow:auto"></main>' +
    scripts.map(src => '<script src="/' + src + '"></script>').join(''));
});

async function main() {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await puppeteer.launch({
      executablePath: process.env.BETA_TEST_BROWSER,
      args: ['--autoplay-policy=no-user-gesture-required'],
    });
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:' + server.address().port);
    const viewport = await page.evaluate(async () => {
      const root = document.querySelector('main');
      const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
      const requested = [], cancelled = [], batches = [];
      let active = 0, peak = 0, enabled = true;
      const foundation = globalThis.PlaybackPreparation;
      const coordinator = foundation.create({
        async resolve(track, { signal }) {
          requested.push(track.id);
          active++;
          peak = Math.max(peak, active);
          await new Promise(resolve => {
            const timer = setTimeout(resolve, 75);
            signal.addEventListener('abort', () => {
              clearTimeout(timer);
              cancelled.push(track.id);
              resolve();
            }, { once: true });
          });
          active--;
          return { result: { generation: track.id }, expiresAt: Date.now() + 10000 };
        },
      });
      const cards = createCardPreparation({ root, coordinator, isEligible: track => enabled && !!track.id,
        settleMs: 120, async knownMany(tracks) { batches.push(tracks.map(track => track.id)); } });
      function render(size, offset) {
        const fragment = document.createDocumentFragment();
        for (let i = 0; i < size; i++) {
          const row = document.createElement('div');
          row.style.height = '90px';
          row.textContent = 'Song ' + (i + offset);
          fragment.append(row);
          cards.observe(row, { id: i + offset });
        }
        root.replaceChildren(fragment);
        root.scrollTop = 0;
      }
      render(100, 1);
      await sleep(600);
      const first = requested.slice();
      root.scrollTop = 8100;
      await sleep(170);
      render(1000, 2001);
      await sleep(600);
      render(1200, 6001);
      await sleep(600);
      const before = requested.length;
      for (let i = 1; i < 10; i++) {
        root.scrollTop = i * 10000;
        await sleep(20);
      }
      await sleep(650);
      const fast = requested.length - before;
      render(100, 1);
      await sleep(600);
      const endPlay = coordinator.beginPlay();
      cards.suspend();
      enabled = false;
      render(100, 4001);
      endPlay();
      cards.resume();
      await sleep(450);
      const disabled = requested.filter(id => id >= 4001 && id < 6001);
      cards.dispose();
      coordinator.clear();
      return { first, fast, peak, cancelled, batches, disabled };
    });
    assert.deepEqual(viewport.first, [1, 2, 3, 4]);
    assert.ok(viewport.fast > 0 && viewport.fast <= 4);
    assert.equal(viewport.peak, 1);
    assert.ok(viewport.cancelled.length);
    assert.ok(viewport.batches.every(batch => batch.length <= 4));
    assert.deepEqual(viewport.disabled, []);
    console.log('Edge viewport', JSON.stringify(viewport));

    const audio = await page.evaluate(async () => {
      const { createAudioBuffer, adoptPreparedAudio, release } = PlaybackAudioBuffer;
      const runtime = [];
      const url = i => '/fixture.wav?record=' + i;
      const expiresAt = Date.now() + 20000;
      let current = document.querySelector('audio');
      async function movement(audio) {
        await audio.play();
        const started = performance.now();
        while (audio.currentTime < 0.025 && performance.now() - started < 2500) {
          await new Promise(resolve => setTimeout(resolve, 10));
        }
        if (audio.currentTime < 0.025) throw Error('audio position did not move');
      }
      let start = performance.now();
      current.src = url(0);
      await movement(current);
      const cold = performance.now() - start;
      const elements = new Set([current]);
      const first = current;
      if (createAudioBuffer({ duration: 2 }, { url: url(9), expiresAt: Date.now() - 1 })) {
        throw Error('expired URL accepted');
      }
      for (const i of [1, 2, 1, 3]) {
        const external = i === 3;
        const media = { url: url(i), expiresAt, format: 'mp3' };
        const standby = createAudioBuffer({ duration: 2, playback_ticket: external },
          external ? { generation: 'prepared', preview: media } : media);
        await standby.ready;
        elements.add(standby.audio);
        if (i === 1 && current === first) {
          if (adoptPreparedAudio(current, standby.audio, { url: url(99) })) throw Error('wrong URL accepted');
          if (adoptPreparedAudio(current, standby.audio, { url: url(i), equalizerEnabled: true })) {
            throw Error('EQ case accepted');
          }
          await new Promise(resolve => current.addEventListener('ended', resolve, { once: true }));
        }
        standby.detach();
        start = performance.now();
        const previous = current;
        current = adoptPreparedAudio(previous, standby.audio, {
          url: url(i), report: stats => runtime.push(stats),
        });
        if (!current) throw Error('valid buffer rejected');
        await movement(current);
        runtime.at(-1).movementMs = performance.now() - start;
        if ([...elements].filter(element => !element.paused).length !== 1) throw Error('overlap');
      }
      release(current);
      return { cold, runtime, elements: elements.size };
    });
    assert.equal(audio.elements, 2);
    assert.equal(audio.runtime.length, 4);
    assert.ok(audio.runtime.every(row => row.used && row.seconds >= 0.5));
    console.log('Edge audio', JSON.stringify(audio));
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
}
main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
