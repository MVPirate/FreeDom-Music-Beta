const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const puppeteer = require('puppeteer-core');

const script = fs.readFileSync('frontend/playback-lab.js');
const seconds = 12;
const pcm = Buffer.alloc(44 + 8000 * seconds, 128);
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
for (let offset = 44; offset < pcm.length; offset++) {
  pcm[offset] = 128 + Math.round(12 * Math.sin((offset - 44) * 2 * Math.PI * 440 / 8000));
}
let allowed = false;
let resolved = 0;
let requested = 0;
const card = { id: 1, title: 'Чекист (explicit)', artist: 'ICEGERGERT, GUF', duration: seconds };
const server = http.createServer((request, response) => {
  const path = new URL(request.url, 'http://localhost').pathname;
  const json = data => {
    response.setHeader('Content-Type', 'application/json');
    response.end(JSON.stringify(data));
  };
  if (path === '/') {
    response.setHeader('Content-Type', 'text/html');
    response.end(`<!doctype html><meta charset="utf-8"><main></main><script>
      function closePlayer() {}
      async function checkedApi(url, options, onHeaders) {
        const response = await fetch(url, options);
        onHeaders?.();
        if (!response.ok) throw Error(response.status);
        return response.json();
      }
      </script><script src="/lab.js"></script>`);
  } else if (path === '/lab.js') {
    response.setHeader('Content-Type', 'text/javascript');
    response.end(script);
  } else if (path === '/api/admin/playback-lab') {
    if (!allowed) response.statusCode = 404;
    json({ tracks: [['Чекист', ['ICEGERGERT', 'GUF']], ['Вторая', ['Fixture']]], blocked: [] });
  } else if (path.includes('/cards/')) {
    if (request.url.endsWith('provider=local')) return json({ cards: [card, { ...card, id: 33 }] });
    if (path.endsWith('/1') && request.url.endsWith('provider=bound')) return json({ cards: [] });
    json({ cards: [path.endsWith('/1') ? { ...card, id: 2, title: 'Вторая' } : card] });
  } else if (path.endsWith('/resolve')) {
    let body = '';
    request.on('data', chunk => { body += chunk; });
    request.on('end', () => {
      const { track_id: id, vps } = JSON.parse(body);
      json({ status: 'ready', url: `/fixture.wav?take=${++resolved}&id=${id}`, duration: seconds, format: 'wav',
        route: vps ? 'vps_file' : 'direct', provider: 'fixture', server_ms: 0 });
    });
  } else if (path === '/fixture.wav') {
    requested++;
    const start = Number(request.headers.range?.match(/^bytes=(\d+)-/)?.[1] || 0);
    response.statusCode = request.headers.range ? 206 : 200;
    response.setHeader('Content-Type', 'audio/wav');
    response.setHeader('Accept-Ranges', 'bytes');
    response.setHeader('Content-Length', pcm.length - start);
    response.setHeader('Cache-Control', 'no-store');
    if (request.headers.range) response.setHeader('Content-Range', `bytes ${start}-${pcm.length - 1}/${pcm.length}`);
    response.end(pcm.subarray(start));
  } else {
    response.statusCode = 404;
    response.end();
  }
});

(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await puppeteer.launch({ executablePath: process.env.BETA_TEST_BROWSER,
      headless: true, args: ['--no-sandbox', '--autoplay-policy=no-user-gesture-required'] });
    const page = await browser.newPage();
    await page.setViewport({ width: 390, height: 844 });
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    const mount = () => page.evaluate(async () => {
      try {
        const config = await checkedApi('/api/admin/playback-lab');
        window.mountPlaybackLab(document.querySelector('main'), config);
      } catch {}
    });
    await mount();
    assert.equal(await page.$('main button'), null);
    allowed = true;
    await mount();
    await page.click('main button');
    const control = key => `[data-lab="${key}"]`;
    const wait = (selector, fragment) => page.waitForFunction(
      (target, text) => document.querySelector(target)?.textContent.includes(text), {}, selector, fragment);
    await wait(control('card'), 'Чекист');
    assert.equal(await page.$eval(control('play'), el => el.disabled), false);
    assert.equal(resolved, 0);
    await page.click(control('play'));
    await wait(control('rows'), 'A → A · started');
    const requestsAfterA = requested;
    await page.select(control('mode'), 'B');
    await page.click(control('prepare'));
    await wait(control('ready'), 'Ссылка готова');
    assert.equal(requested, requestsAfterA);
    await page.click(control('play'));
    await wait(control('rows'), 'B → B · started');
    assert.equal(resolved, 2);
    await page.select(control('mode'), 'C');
    await page.click(control('prepare'));
    await wait(control('ready'), 'буфер');
    const requestsAfterPreparation = requested;
    const preparedSrc = await page.$eval('audio[hidden]', audio => audio.currentSrc);
    await page.click(control('play'));
    await wait(control('rows'), 'C → C · started');
    assert.equal(await page.$eval('audio[controls]', audio => audio.currentSrc), preparedSrc);
    assert.equal(requested, requestsAfterPreparation);
    await page.select(control('mode'), 'D');
    await page.click(control('play'));
    await wait(control('rows'), 'D → D · started');
    assert.equal(resolved, 4);
    const rows = await page.evaluate(() => JSON.parse(localStorage.getItem('freedom-playback-lab-v1'))[0].rows);
    console.log(JSON.stringify(rows.map(row => ({ mode: row.mode, progress_ms: row.progress_ms,
      buffer_s: row.attempts[0].buffer_s }))));
    await page.select(control('slot'), '1');
    await wait(control('card'), 'Вторая');
    assert.equal(await page.$eval(control('play'), el => el.disabled), false);
    await page.select(control('slot'), '0');
    await page.select(control('mode'), 'C');
    await page.click(control('auto'));
    await page.click(control('play'));
    await wait(control('ready'), 'Вторая · буфер');
    await page.$eval('audio[controls]', audio => { audio.currentTime = audio.duration - .12; });
    await page.waitForFunction(() => {
      const result = JSON.parse(localStorage.getItem('freedom-playback-lab-v1'))[0].rows.at(-1);
      return result.trigger === 'auto' && result.actual === 'C' && result.outcome === 'started';
    });
    assert.equal(await page.$$eval('audio', elements => elements.filter(audio => !audio.paused).length), 1);
    await page.click(control('ping'));
    await wait(control('status'), 'HTTPS');
    await page.evaluate(() => Object.defineProperty(navigator, 'clipboard',
      { value: { writeText: async data => { window.exported = JSON.parse(data); } } }));
    await page.click(control('export'));
    await wait(control('status'), 'скопированы');
    assert.ok(await page.evaluate(() => window.exported[0].rows.length >= 5));
    await page.click(control('stop'));
    await page.click(control('new'));
    await wait(control('status'), 'Новая серия');
    await page.select(control('provider'), 'local');
    await page.click(control('catalog'));
    await wait(control('status'), 'выберите карточку');
    assert.equal(await page.$eval(control('play'), el => el.disabled), true);
    await page.select(control('card'), '1');
    assert.equal(await page.$eval(control('play'), el => el.disabled), false);
    await page.click(control('close'));
    await page.waitForFunction(() => !document.querySelector('audio'));
  } finally {
    await browser?.close();
    server.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
