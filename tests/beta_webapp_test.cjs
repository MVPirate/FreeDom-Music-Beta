// Run with NODE_PATH pointing to a directory containing puppeteer-core.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const puppeteer = require('puppeteer-core');

async function main() {
  const index = fs.readFileSync(path.resolve(__dirname, '../frontend/index.html'));
  const submissions = [];
  let settingsRequests = 0;
  let currentRequests = 0;
  let healthRequests = 0;
  let betaEnabled = true;
  let admission;
  let currentBatch;
  let pointsToday = 10;
  let autoAdmission = false;
  let activityPolls = 0;
  let offlineCreates = 0;
  const waiting = {id: 'waiting-test', title: 'Плейлист', destination_title: 'Лайки', playlist_id: null,
    counts: {ready: 1, admission: 7}, search_state: 'waiting', active_limit: 10,
    destination_exists: true, can_open: true};
  const server = http.createServer(async (req, res) => {
    if (req.url === '/') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      return res.end(index);
    }
    if (req.url.split('?')[0] === '/api/beta') {
      if (++settingsRequests === 1) {
        res.statusCode = 503;
        return res.end('API is restarting');
      }
      if (admission) return res.end(JSON.stringify({enabled: true, admission, auto_admission: autoAdmission,
        channel_url: 'https://t.me/FM_bot_channel'}));
      return res.end(JSON.stringify({enabled: betaEnabled, search: true, limits: {daily: 100, total: 500, active: 10},
        queue: {waiting: 7, working: 2}}));
    }
    if (req.url === '/api/beta/admission' && req.method === 'POST') {
      if (autoAdmission) {
        admission = undefined;
        return res.end(JSON.stringify({admission: 'admitted'}));
      }
      admission = 'waiting';
      return res.end(JSON.stringify({admission}));
    }
    if (req.url === '/api/playlist-import/preview' && req.method === 'POST') {
      const parts = [];
      for await (const chunk of req) parts.push(chunk);
      const {url} = JSON.parse(Buffer.concat(parts));
      return res.end(JSON.stringify({id: 'preview-fixture', title: 'Плейлист', total: 3, ready: 2,
        search: 0, duplicates: 1, metadata_only: true,
        source: url.includes('vk.ru') ? 'vk' : 'yandex'}));
    }
    if (req.url === '/api/playlist-import/current') {
      currentRequests++;
      return res.end(JSON.stringify({batch: currentBatch || null}));
    }
    if (req.url === '/api/profile') {
      return res.end(JSON.stringify({points: 0, level: 'Новичок', is_admin: true,
        points_earned_today: pointsToday}));
    }
    if (req.url.startsWith('/api/search?')) {
      const query = new URL(req.url, 'http://localhost').searchParams.get('q');
      const album = {album_id: '41', title: 'Баста / Гуф', artist: 'Баста', year: 2010};
      return res.end(JSON.stringify({tracks: [], artist_page: query === 'Баста' ? 'Баста' : null,
        albums: query === 'Баста' ? [] : [album]}));
    }
    if (req.url.startsWith('/api/artist_albums/41?')) {
      return res.end(JSON.stringify({album: {title: 'Баста / Гуф', year: 2010, tracks: []}}));
    }
    if (req.url.startsWith('/api/artist_tracks?')) {
      return res.end(JSON.stringify({profile: {artist: 'Баста', track_count: 0}, tracks: [], total: 0}));
    }
    if (req.url.startsWith('/api/admin/playlist-import-activity')) {
      const params = new URL(req.url, 'http://localhost').searchParams;
      const item = (id, title, source, published) => ({id, title, source, published, artist: 'Гуф'});
      const entries = params.has('before') ? [item(1, 'История', 'yandex', false)]
        : params.has('after') ? (++activityPolls === 1 ? [item(3, 'Новый трек', 'yandex', true)] : [])
        : [item(2, 'Трек VK', 'vk', true)];
      return res.end(JSON.stringify({entries, has_more: params.size === 0}));
    }
    if (req.url === '/api/admin/server-health') {
      healthRequests++;
      const gib = 1024 ** 3;
      return res.end(JSON.stringify({
        sampled_at: Math.floor(Date.now() / 1000), cpu: {used_percent: 87, io_wait_percent: 2, cores: 4},
        memory: {used_percent: 75, used_bytes: 3 * gib, total_bytes: 4 * gib}, swap: {total_bytes: 0},
        disk: {used_percent: 97, used_bytes: 97 * gib, total_bytes: 100 * gib, available_bytes: 3 * gib},
        load_average: [1, 0.3, 0.1], import_queue: {working: 5, waiting: 12, deferred: 4},
        api: {requests: 170, errors_5xx: 2, error_percent: 1.18, p95_ms: 620},
        import_queue_health: {oldest_active_seconds: 900, ready: 20, failed: 1, retry_reasons: {timeout: 4}},
      }));
    }
    if (req.url === '/api/playlists/42') {
      return res.end(JSON.stringify({playlist: {id: 42, title: 'Плейлист назначения'}, tracks: []}));
    }
    if (req.url === '/api/offline/beta-preview?playlist_id=42') {
      return res.end(JSON.stringify({remaining_today: 4, remaining_total: 9, new_tracks: 120}));
    }
    if (req.url === '/api/offline/42' && req.method === 'POST') {
      offlineCreates++;
      return res.end(JSON.stringify({ok: true}));
    }
    if (req.url === '/api/playlist-import/waiting-test') {
      return res.end(JSON.stringify(waiting));
    }
    if (req.url === '/api/beta/feedback') {
      const request = [];
      for await (const chunk of req) request.push(chunk);
      submissions.push(JSON.parse(Buffer.concat(request)));
      res.statusCode = submissions.length === 1 ? 503 : 200;
      return res.end(JSON.stringify(res.statusCode === 200 ? {ok: true} : {detail: 'Повторите отправку'}));
    }
    res.end(JSON.stringify({tracks: [], playlists: [], items: [], batches: []}));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    const root = `http://127.0.0.1:${server.address().port}`;
    browser = await puppeteer.launch({executablePath: process.env.BETA_TEST_BROWSER});
    const page = await browser.newPage();
    await page.setViewport({width: 390, height: 844, isMobile: true, hasTouch: true});
    await page.setRequestInterception(true);
    page.on('request', request => request.url().startsWith(root) ? request.continue() : request.abort());
    await page.evaluateOnNewDocument(() => {
      window.Telegram = {WebApp: new Proxy({initData: 'fixture', initDataUnsafe: {user: {id: 42, first_name: 'Test'}}}, {
        get: (target, key) => key in target ? target[key] : () => {},
      })};
    });
    await page.goto(root, {waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#beta-info-button', {visible: true});
    assert.ok(settingsRequests >= 2);
    for (const tab of ['search', 'profile', 'playlists', 'market']) {
      await page.click('#nav-' + tab);
      await page.waitForSelector('#tab-' + tab + '.active', {visible: true});
      await page.click('#beta-quick-feedback');
      await page.waitForSelector('#beta-feedback-text', {visible: true});
      await page.keyboard.press('Escape');
      await page.waitForSelector('#ui-dialog', {hidden: true});
    }
    await page.evaluate(() => document.getElementById('player-bar').classList.add('show'));
    await page.waitForSelector('#player-bar', {visible: true});
    await page.click('#beta-info-button');
    await page.waitForSelector('#ui-dialog[open]', {visible: true});
    assert.match(await page.$eval('#ui-dialog-body', element => element.textContent), /импортировать карточки треков/);
    assert.match(await page.$eval('#ui-dialog-body', element => element.textContent), /Итоги беты/);
    assert.equal(await page.$('#ui-dialog-body button'), null);
    await page.keyboard.press('Escape');
    await page.waitForSelector('#ui-dialog', {hidden: true});
    await page.click('#beta-quick-feedback');
    await page.type('#beta-feedback-text', 'Проверка отправки обращения');
    const textareaFits = await page.$eval('#beta-feedback-text', element => {
      const rect = element.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= window.innerWidth;
    });
    assert.ok(textareaFits);
    await page.click('.beta-feedback-form button');
    await page.waitForFunction(() => document.querySelector('.beta-feedback-form [role="status"]').textContent.includes('Повторите'));
    await page.click('.beta-feedback-form button');
    await page.waitForFunction(() => document.querySelector('.beta-feedback-form [role="status"]').textContent.includes('сохранено'));
    assert.deepEqual(submissions[0], submissions[1]);
    await page.keyboard.press('Escape');
    await page.waitForSelector('#ui-dialog', {hidden: true});
    assert.ok(await page.$eval('#player-bar', element => element.classList.contains('show')));
    await page.evaluate(batch => showPlaylistImportStatus(batch), waiting);
    await page.waitForSelector('.beta-import-queue', {visible: true});
    assert.match(await page.$eval('.beta-import-queue', element => element.textContent), /Ждут — 7.*В работе — 2/);
    assert.match(await page.$eval('#playlist-import-admission', element => element.textContent), /все 10 мест/);
    await page.keyboard.press('Escape');
    await page.waitForSelector('#ui-dialog', {hidden: true});
    currentBatch = {...waiting, total: 8, search_state: 'active'};
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#import-strip', {visible: true});
    assert.match(await page.$eval('#import-strip-heading', el => el.textContent), /12%/);
    await page.evaluate(() => document.getElementById('player-bar').classList.add('show'));
    await page.waitForFunction(() => {
      const strip = document.getElementById('import-strip').getBoundingClientRect();
      const player = document.getElementById('player-bar').getBoundingClientRect();
      return player.bottom <= innerHeight && strip.bottom < player.top;
    });
    for (const tab of ['search', 'profile', 'playlists', 'market']) {
      await page.click('#nav-' + tab);
      await page.waitForSelector('#tab-' + tab + '.active', {visible: true});
      await page.waitForSelector('#import-strip', {visible: true});
    }
    await page.click('#import-strip-listen');
    await page.waitForSelector('#liked-search', {visible: true});
    currentBatch = {...currentBatch, playlist_id: 42, destination_title: 'Плейлист назначения'};
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#import-strip-listen', {visible: true});
    await page.click('#import-strip-listen');
    await page.waitForFunction(() => document.querySelector('#playlists-list h2')?.textContent === 'Плейлист назначения');
    await page.evaluate(() => {
      Object.defineProperty(document, 'hidden', { value: true, configurable: true });
      document.dispatchEvent(new Event('visibilitychange'));
    });
    const pausedAt = currentRequests;
    await new Promise(resolve => setTimeout(resolve, 4200));
    assert.equal(currentRequests, pausedAt);
    currentBatch = {...waiting, total: 8, counts: {ready: 6, moderation: 2}, search_state: 'review'};
    betaEnabled = false;
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#import-strip', {visible: true});
    await page.waitForSelector('#beta-bar', {hidden: true});
    assert.match(await page.$eval('#import-strip-summary', el => el.textContent), /Ещё 2 на модерации/);
    await page.reload({waitUntil: 'domcontentloaded'});
    const currentResponse = page.waitForResponse(response => response.url().endsWith('/api/playlist-import/current'));
    await page.evaluate(() => pollCurrentImport());
    await currentResponse;
    await page.waitForSelector('#import-strip', {hidden: true});
    const idleRequests = currentRequests;
    await new Promise(resolve => setTimeout(resolve, 5200));
    assert.equal(currentRequests, idleRequests);
    admission = 'subscribe_channel';
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('[data-admission-channel]', {visible: true});
    await page.evaluate(() => { tg.openTelegramLink = url => window.subscriptionChannel = url; });
    await page.click('[data-admission-channel]');
    assert.equal(await page.evaluate(() => window.subscriptionChannel), 'https://t.me/FM_bot_channel');
    assert.match(await page.$eval('[data-admission-action]', el => el.textContent), /Проверить подписку/);
    admission = 'not_requested';
    await page.click('[data-admission-action]');
    await page.waitForFunction(() => document.querySelector('[data-admission-action]')?.textContent === 'Записаться');
    await page.waitForSelector('[data-admission-channel]', {hidden: true});
    assert.equal(await page.$eval('#ui-dialog-close', element => element.hidden), true);
    const gatedRequests = currentRequests;
    await page.click('[data-admission-action]');
    await page.waitForFunction(() => document.querySelector('[data-admission-status]')?.textContent.includes('списке ожидания'));
    assert.equal(currentRequests, gatedRequests);
    admission = undefined;
    betaEnabled = true;
    await page.click('[data-admission-action]');
    await page.waitForSelector('#beta-info-button', {visible: true});
    await page.waitForSelector('#ui-dialog', {hidden: true});
    await page.waitForSelector('#nav-admin', {visible: true});
    await page.click('#nav-admin');
    await page.waitForFunction(() => document.getElementById('admin-server-metrics').textContent.includes('87%'));
    assert.match(await page.$eval('#admin-server-alerts', el => el.textContent), /CPU.*85%/);
    assert.match(await page.$eval('#admin-server-alerts', el => el.textContent), /5 ГиБ/);
    assert.match(await page.$eval('#admin-server-alerts', el => el.textContent), /p95.*500 мс/);
    assert.match(await page.$eval('#admin-service-metrics', el => el.textContent), /Таймаут/);
    await page.click('#import-activity summary');
    await page.waitForSelector('#import-activity-rows .import-activity-row');
    assert.match(await page.$eval('#import-activity-rows', el => el.textContent), /Новый в базе · VK/);
    await page.click('#import-activity-more');
    await page.waitForFunction(() => document.getElementById('import-activity-rows').textContent.includes('Уже был в базе'));
    await page.waitForFunction(() => document.querySelector('.import-activity-row')?.textContent.includes('Новый трек'));
    assert.match(await page.$eval('.import-activity-row', el => el.textContent), /Новый в базе · Яндекс Музыка/);

    await page.click('#nav-profile');
    await page.waitForSelector('#profile-usage', {visible: true});
    assert.equal(await page.$('#profile-import-today'), null);
    assert.equal(await page.$('#profile-import-total'), null);
    assert.equal(await page.$eval('#profile-points-today', el => el.textContent), '10');
    pointsToday = 20;
    await page.evaluate(() => renderImportStrip({id: 'changed', total: 1, counts: {ready: 1}, search_state: 'done'}));
    await page.waitForFunction(() => document.getElementById('profile-points-today').textContent === '20');

    await page.click('#nav-search');
    await page.type('#search-input', 'Баста');
    await page.evaluate(() => searchMusic());
    await page.waitForSelector('.search-catalog-result', {visible: true});
    await page.click('.search-catalog-result');
    await page.waitForSelector('#artist-profile-container', {visible: true});
    assert.equal(await page.$eval('#artist-profile-name', el => el.textContent), 'Баста');
    await page.evaluate(() => {
      document.getElementById('search-input').value = 'баста гуф 2010';
      return searchMusic();
    });
    await page.waitForSelector('.search-catalog-result', {visible: true});
    await page.click('.search-catalog-result');
    await page.waitForFunction(() => document.getElementById('artist-album-heading')?.textContent === 'Баста / Гуф');
    await page.click('#artist-album-screen .artist-album-back');
    await page.waitForSelector('.search-catalog-result', {visible: true});
    await page.click('#nav-admin');
    const refreshed = page.waitForResponse(response => response.url().endsWith('/api/admin/server-health'));
    await refreshed;
    await page.click('#nav-search');
    const offTab = healthRequests;
    await new Promise(resolve => setTimeout(resolve, 5200));
    assert.equal(healthRequests, offTab);
    await page.evaluate(() => document.getElementById('ui-dialog').close());
    for (const width of [1280, 390, 320]) {
      await page.setViewport({width, height: 844, isMobile: width < 500, hasTouch: width < 500});
      for (const design of ['current', 'new']) {
        for (const [url, provider] of [
          ['https://vk.ru/music/playlist/1_2', 'VK Музыка'],
          ['https://music.yandex.ru/users/test/playlists/1', 'Яндекс Музыка'],
        ]) {
          await page.evaluate(({design, url}) => {
            if (design === 'new') document.body.dataset.design = 'new';
            else delete document.body.dataset.design;
            openPlaylistImport();
            const form = document.getElementById('playlist-import-link');
            form.elements.url.value = url;
            form.requestSubmit();
          }, {design, url});
          await page.waitForSelector('#playlist-import-preview select', {visible: true});
          assert.ok(await page.$eval('#playlist-import-preview', (element, provider) =>
            element.textContent.includes(provider), provider));
          assert.match(await page.$eval('#playlist-import-preview', el => el.textContent), /Карточки к импорту — 2/);
          assert.ok(await page.$eval('#ui-dialog', element =>
            element.getBoundingClientRect().left >= 0 &&
            element.getBoundingClientRect().right <= window.innerWidth &&
            element.scrollWidth <= element.clientWidth + 2));
          await page.evaluate(() => document.getElementById('ui-dialog').close());
        }
      }
    }
    console.log('Import preview: both designs and both sources at 1280, 390 and 320 px');
    let quotaNotice;
    page.once('dialog', async dialog => {
      quotaNotice = dialog.message();
      await dialog.dismiss();
    });
    await page.evaluate(() => {
      offlinePilot = true;
      return createOfflinePlaylist(42);
    });
    assert.match(quotaNotice, /120.*сегодня: 4.*за бету: 9/);
    assert.equal(offlineCreates, 0);
    autoAdmission = true;
    admission = 'waiting';
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.waitForSelector('#beta-info-button', {visible: true});
    assert.equal(admission, undefined);
    await page.waitForSelector('#ui-dialog', {hidden: true});
    console.log('390 px: beta flows, waiting list and admin health refresh/stop passed');
  } finally {
    if (browser) await browser.close();
    server.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
