// Copyright (c) 2026 aMule Team
// SPDX-License-Identifier: GPL-2.0-or-later
//
// Start scripts/webui-dev-fixture.py --embedded, then:
// AMULE_EMBEDDED_URL=http://127.0.0.1:14714 node unittests/browser-tests/embedded-uploads.cjs
// Requires Playwright (not Puppeteer). AMULE_BROWSER_EXECUTABLE selects Chromium.
// AMULE_EMBEDDED_PASSWORD defaults to the isolated fixture password, regression.
// AMULE_EMBEDDED_COUNTRY optionally requires a known country from a deterministic MMDB fixture.
// AMULE_BROWSER_OUTPUT optionally saves screenshots.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { repoRoot, launchBrowser, collectPageErrors, run } = require('./lib/harness.cjs');

const origin = process.env.AMULE_EMBEDDED_URL;
assert.ok(origin, 'Set AMULE_EMBEDDED_URL to a running real amuled fixture with --embedded');
const password = process.env.AMULE_EMBEDDED_PASSWORD || 'regression';

async function eventually(page, predicate, arg) {
  await page.waitForFunction(predicate, arg, { timeout: 15000 });
}

async function loadedFlag(page, country, density = 1) {
  await eventually(page, ({ country, density }) => {
    const image = document.querySelector('.uploads tbody .upload-flag');
    return image && !image.hidden && image.complete && image.naturalWidth > 0
      && image.currentSrc.endsWith(`/ui/flags/${country}${density === 1 ? '' : '-' + density + 'x'}.png`);
  }, { country, density });
}

async function screenshot(page, name) {
  if (process.env.AMULE_BROWSER_OUTPUT) {
    fs.mkdirSync(process.env.AMULE_BROWSER_OUTPUT, { recursive: true });
    await page.screenshot({ path: path.join(process.env.AMULE_BROWSER_OUTPUT, name), fullPage: true });
  }
}

run(async () => {
  const { formatBytes, formatRate } = await import('../../webui/format.js');
  const browser = await launchBrowser();
  const context = await browser.newContext({ viewport: { width: 1200, height: 850 } });
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  const errors = collectPageErrors(page);
  const requests = [];
  page.on('request', request => requests.push(new URL(request.url()).pathname));
  await page.addInitScript(() => {
    window.cspViolations = [];
    document.addEventListener('securitypolicyviolation', event => {
      window.cspViolations.push(event.violatedDirective);
    });
  });
  const response = await page.goto(origin);
  assert.equal(response.status(), 200);
  assert.match(response.headers()['content-security-policy'], /script-src 'self'/);
  const moduleResponse = await context.request.get(new URL('/ui/views/uploads.js', origin).href);
  assert.equal(await moduleResponse.text(), fs.readFileSync(
    path.join(repoRoot, 'webui/views/uploads.js'), 'utf8'), 'Rebuild amuled: the embedded uploads module is stale');
  await page.getByLabel('EC password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Log in', exact: true }).click();
  await page.locator('nav a[data-route="uploads"]').waitFor({ state: 'visible', timeout: 95000 });
  const realResponse = page.waitForResponse(response => new URL(response.url()).pathname === '/uploads'
    && response.request().method() === 'GET');
  await page.locator('nav a[data-route="uploads"]').click();
  const real = await (await realResponse).json();
  assert.ok(real.uploads.length > 0, 'The real daemon fixture needs an active upload peer');
  for (const upload of real.uploads) {
    assert.equal(typeof upload.client.id, 'string');
    assert.ok(upload.client.id.length);
    for (const field of ['name', 'software', 'address', 'country']) {
      assert.equal(typeof upload.client[field], 'string', field);
    }
    assert.equal(typeof upload.client.port, 'number');
  }
  if (process.env.AMULE_EMBEDDED_COUNTRY) {
    assert.equal(real.uploads[0].client.country, process.env.AMULE_EMBEDDED_COUNTRY,
      'The real daemon should resolve the fixture peer using the local MMDB');
  }
  await eventually(page, () => document.querySelectorAll('.uploads > tbody').length > 0);
  await eventually(page, () => [...document.querySelectorAll('.upload-flag')]
    .every(image => image.complete && image.naturalWidth > 0 && !image.hidden));
  if (process.env.AMULE_EMBEDDED_COUNTRY) {
    await loadedFlag(page, process.env.AMULE_EMBEDDED_COUNTRY);
  }
  const realGroup = page.locator('.uploads > tbody').first();
  const realButton = realGroup.getByRole('button');
  assert.equal(await realButton.getAttribute('aria-expanded'), 'false');
  const detailId = await realButton.getAttribute('aria-controls');
  assert.equal(await page.locator(`[id="${detailId}"]`).getAttribute('hidden'), '');
  const beforeClick = requests.length;
  await realButton.click();
  assert.equal(await realButton.getAttribute('aria-expanded'), 'true');
  const peer = real.uploads[0].client;
  const host = peer.address.includes(':') ? `[${peer.address}]` : peer.address;
  assert.deepEqual(await realGroup.locator('dd').allTextContents(), [
    peer.name || 'Unknown', peer.software || 'Unknown',
    peer.address ? `${host}:${peer.port || 0}` : 'Unknown',
    formatRate(real.uploads[0].upload_rate), formatBytes(real.uploads[0].session_uploaded),
  ]);
  assert.ok(!requests.slice(beforeClick).some(url => !['/stats', '/uploads'].includes(url)),
    'Expanding details must not call a per-client endpoint');
  await realButton.click();
  assert.equal(await realButton.getAttribute('aria-expanded'), 'false');
  console.log('PASS: real embedded module, authenticated uploads API, loaded flag and live peer disclosure');

  // Only the API payload varies below; HTML, modules, CSS and PNGs still come from amuled.
  const base = real.uploads[0];
  const one = {
    ...base, name: 'same-file <img src=x>.bin', upload_rate: 2048, session_uploaded: 1024,
    client: { id: 'playwright-one', name: '<b>Peer one</b>', software: 'aMule 2.3.3',
      address: '2001:db8::1', port: 4662, country: 'it' },
  };
  const two = {
    ...one, client: { id: 'playwright-two', name: 'Peer two', software: '',
      address: '', port: 0, country: '' },
  };
  let items = [one, two];
  let geoipSource = 'dbip';
  let polls = 0;
  await page.route('**/uploads', async route => {
    polls++;
    await route.fulfill({ json: { ...real, geoip_source: geoipSource,
      uploads: items, count: items.length, truncated: false } });
  });
  await eventually(page, () => document.querySelectorAll('.uploads > tbody').length === 2);
  await loadedFlag(page, 'it');
  await page.locator('.geoip-attribution a[href="https://db-ip.com"]').waitFor({ state: 'visible' });
  assert.equal(await page.locator('.geoip-attribution a[href="https://creativecommons.org/licenses/by/4.0/"]')
    .textContent(), 'CC BY 4.0');
  const first = page.locator('.uploads > tbody').filter({ has: page.getByText('<b>Peer one</b>', { exact: true }) });
  const second = page.locator('.uploads > tbody').filter({ has: page.getByText('Peer two', { exact: true }) });
  const button = first.getByRole('button');
  assert.match(await button.getAttribute('aria-label'), /estimated IP location: IT/);
  assert.equal(await first.locator('.upload-file .ellipsis').textContent(), one.name);
  assert.equal(await first.locator('b').count(), 0, 'Peer text must not become HTML');
  assert.equal(await first.locator('.upload-file img').count(), 1, 'Filename must not become HTML');
  await button.focus();
  await page.keyboard.press('Enter');
  assert.equal(await button.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(await first.locator('dd').allTextContents(),
    ['<b>Peer one</b>', 'aMule 2.3.3', '[2001:db8::1]:4662', '2.00 KiB/s', '1.00 KiB']);
  assert.equal(await first.locator('.upload-detail td').getAttribute('colspan'), '3');
  await eventually(page, () => {
    const image = document.querySelector('.uploads .upload-flag');
    const button = document.querySelector('.uploads .upload-disclosure');
    return image && button && image.getBoundingClientRect().right
      <= button.parentElement.querySelector('.ellipsis').getBoundingClientRect().left;
  });
  assert.equal(await second.getByRole('button').getAttribute('aria-expanded'), 'false');
  await eventually(page, () => {
    const image = document.querySelectorAll('.uploads > tbody')[1]?.querySelector('img');
    return image?.naturalWidth > 0 && image.currentSrc.endsWith('/ui/flags/unknown.png');
  });

  const oldPolls = polls;
  geoipSource = 'maxmind';
  items = [two, { ...one, upload_rate: 4096 }];
  await eventually(page, () => document.querySelector('.uploads > tbody dd')?.textContent === 'Peer two');
  assert.ok(polls > oldPolls);
  assert.equal(await page.locator('.uploads > thead').count(), 1);
  assert.equal(await page.locator('.uploads > thead').evaluate(node => node.nextElementSibling.tagName), 'TBODY');
  assert.equal(await button.getAttribute('aria-expanded'), 'true', 'Expansion follows client ID, not file or row index');
  assert.equal(await button.evaluate(node => document.activeElement === node), true, 'Focus survives reorder');
  assert.equal(await first.locator('dd').nth(3).textContent(), '4.00 KiB/s');
  await page.locator('.geoip-attribution a[href="https://www.maxmind.com"]').waitFor({ state: 'visible' });
  await page.keyboard.press('Space');
  assert.equal(await button.getAttribute('aria-expanded'), 'false');
  await screenshot(page, 'embedded-uploads-desktop.png');

  await page.setViewportSize({ width: 390, height: 844 });
  await button.click();
  const detailBox = await first.locator('.upload-detail').boundingBox();
  const groupBox = await first.boundingBox();
  assert.ok(Math.abs(detailBox.width - groupBox.width) <= 2, 'Mobile details span the upload card');
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await screenshot(page, 'embedded-uploads-phone.png');

  // A new file identity must not inherit expansion, and disappearing clients lose their state.
  items = [{ ...one, hash: 'f'.repeat(32) }];
  geoipSource = 'custom';
  await eventually(page, () => document.querySelectorAll('.uploads > tbody').length === 1
    && document.querySelector('.uploads dd')?.textContent === '<b>Peer one</b>');
  assert.equal(await page.locator('.upload-disclosure').getAttribute('aria-expanded'), 'false');
  assert.match(await page.locator('.geoip-attribution').textContent(), /custom database/);
  items = [];
  geoipSource = '';
  await page.locator('.empty').waitFor({ state: 'visible' });
  assert.equal(await page.locator('.geoip-attribution').isVisible(), false);
  items = [one];
  await page.locator('.upload-disclosure').waitFor({ state: 'visible' });
  assert.equal(await page.locator('.upload-disclosure').getAttribute('aria-expanded'), 'false');

  // Unsupported country codes use the real unknown image.
  items = [{ ...one, client: { ...one.client, country: 'zz' } }];
  await loadedFlag(page, 'unknown');
  assert.match(await page.locator('.upload-disclosure').getAttribute('aria-label'), /estimated IP location: unknown/);
  assert.deepEqual(errors, []);
  assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
  const token = await page.evaluate(() => sessionStorage.getItem('amule.token'));
  assert.equal(typeof token, 'string');
  assert.ok(token.length);
  await context.close();
  console.log('PASS: same-file peers, keyboard/ARIA, text safety, polling/reorder/focus, removal, responsive and unknown fallback');

  // A fresh context prevents previously decoded unknown artwork from masking image failures.
  const failed = await browser.newContext({ viewport: { width: 390, height: 844 } });
  await failed.addInitScript(token => sessionStorage.setItem('amule.token', token), token);
  const failedPage = await failed.newPage();
  const failedErrors = collectPageErrors(failedPage);
  const imageRequests = [];
  await failedPage.route('**/uploads', route => route.fulfill({
    json: { ...real, uploads: [{ ...one, client: { ...one.client, country: 'de' } }],
      count: 1, truncated: false },
  }));
  await failedPage.route('**/ui/flags/*.png', async route => {
    imageRequests.push(route.request().url());
    await route.fulfill({ status: 404, body: '' });
  });
  await failedPage.goto(new URL('/#/uploads', origin).href);
  await eventually(failedPage, () => document.querySelector('.upload-flag')?.hidden);
  assert.ok(imageRequests.length <= 2, `Flag errors must be bounded, got ${imageRequests.length}`);
  const failedImageRequests = imageRequests.length;
  await failedPage.waitForResponse(response => new URL(response.url()).pathname === '/uploads');
  await failedPage.waitForFunction(() => document.querySelector('.upload-flag')?.hidden);
  assert.equal(imageRequests.length, failedImageRequests, 'Polling must not retry failed images endlessly');
  const textButton = failedPage.getByRole('button', { name: /Client details for/ });
  await textButton.focus();
  await failedPage.keyboard.press('Enter');
  assert.equal(await textButton.getAttribute('aria-expanded'), 'true');
  assert.deepEqual(failedErrors, []);
  await failed.close();
  console.log('PASS: image-failure text fallback remains keyboard-operable without a retry loop');

  for (const scale of [2, 3]) {
    const dense = await browser.newContext({ viewport: { width: 1200, height: 850 }, deviceScaleFactor: scale });
    await dense.addInitScript(token => sessionStorage.setItem('amule.token', token), token);
    const densePage = await dense.newPage();
    const denseErrors = collectPageErrors(densePage);
    await densePage.route('**/uploads', route => route.fulfill({
      json: { ...real, uploads: [one], count: 1, truncated: false },
    }));
    await densePage.goto(new URL('/#/uploads', origin).href);
    await loadedFlag(densePage, 'it', scale);
    const box = await densePage.locator('.upload-flag').boundingBox();
    assert.equal(box.width, 16);
    assert.equal(box.height, 12);
    assert.deepEqual(denseErrors, []);
    await screenshot(densePage, `embedded-uploads-${scale}x.png`);
    await dense.close();
    console.log(`PASS: real embedded ${scale}x PNG loads with 16x12 logical size`);
  }
});
