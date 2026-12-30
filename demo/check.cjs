// check.cjs — Tries the built demo in a real browser, before it is published.
//   npm install --no-save playwright && npx playwright install chromium
//   node demo/check.cjs [address] [picture to save]
const http = require('http'), fs = require('fs'), path = require('path');
const { chromium } = require('playwright');

const SITE = path.join(__dirname, 'site');
const TYPES = { '.html': 'text/html', '.js': 'text/javascript', '.zip': 'application/zip' };
const server = http.createServer((req, res) => {
  const name = path.join(SITE, path.normalize(new URL(req.url, 'http://x').pathname).replace(/^\/demo\//, '/').replace(/\/$/, '/index.html'));
  if (!name.startsWith(SITE) || !fs.existsSync(name)) return res.writeHead(404).end();
  res.writeHead(200, { 'Content-Type': TYPES[path.extname(name)] ?? 'application/octet-stream' }).end(fs.readFileSync(name));
});
const must = (ok, what) => { if (!ok) throw new Error('Failed: ' + what); console.log('ok   ' + what); };

(async () => {
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const address = process.argv[2] || `http://127.0.0.1:${server.address().port}/demo/`;      // in a folder, as on GitHub Pages
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ viewport: { width: 1400, height: 1000 }, acceptDownloads: true });
    const problems = [], posts = [];
    page.on('pageerror', e => problems.push(e.message));
    page.on('console', m => m.type() === 'error' && problems.push(m.text()));
    page.on('request', r => r.method() !== 'GET' && posts.push(r.url()));
    const began = Date.now(), seconds = () => ((Date.now() - began) / 1000).toFixed(0) + ' s';
    const verdict = async () => {
      await page.waitForFunction(() => /^(Passes|Meets|\d+ things?)/.test(document.getElementById('verdict').textContent)
        || !document.getElementById('error').hidden || /not (start|load)/.test(document.getElementById('demo-state').textContent), null, { timeout: 300000 });
      if (await page.locator('#error').isVisible()) throw new Error(await page.locator('#error').textContent() + problems.join('\n'));
      return page.locator('#verdict').textContent();
    };
    const download = async (fmt, magic) => {
      const [file] = await Promise.all([page.waitForEvent('download', { timeout: 300000 }), page.click(`[data-fmt=${fmt}]`)]);
      must(fs.readFileSync(await file.path()).subarray(0, magic.length).toString('latin1') === magic, `${file.suggestedFilename()} (${seconds()})`);
    };

    await page.goto(address);
    await page.waitForFunction(() => /Ready|not (start|load)/.test(document.getElementById('demo-state').textContent), null, { timeout: 300000 });
    must(await page.locator('#demo-state').textContent() === 'Ready.', `it starts (${seconds()}) ${problems.join(' ')}`);

    await page.click('[data-sample*=bracket]');
    must(/^Passes/.test(await verdict()), `a sample is drawn and checked: ${await verdict()} (${seconds()})`);
    must(await page.locator('.sheet img').evaluateAll(all => all.length === 4 && all.every(i => i.naturalWidth > 1000)), 'four sheets are shown');
    must((await page.locator('.sheet').first().getAttribute('href')).startsWith('blob:'), 'the sheets link to the PDF');
    if (process.argv[3]) await page.screenshot({ path: process.argv[3] });
    await download('pdf', '%PDF');
    await download('svg', 'PK');
    await download('png', '\x89PNG');

    await page.click('text=Utility patent');
    await page.waitForFunction(() => document.querySelectorAll('.sheet').length === 2, null, { timeout: 300000 });
    await page.click('#number-mode');
    const box = await page.locator('.sheet').first().boundingBox();
    await page.mouse.click(box.x + box.width * 0.5, box.y + box.height * 0.27);
    await page.fill('#number-name', 'plate');
    await page.click('#number-form [type=submit]');
    await page.waitForSelector('.handle', { timeout: 120000 });
    must(await page.locator('#parts li').count() === 1, `a part number is placed (${seconds()})`);
    await verdict();

    await page.setInputFiles('#file-input', { name: 'broken.stl', mimeType: 'model/stl', buffer: Buffer.from('not a model') });
    await page.waitForSelector('#error:visible', { timeout: 120000 });
    must(true, 'a broken file gets a message: ' + await page.locator('#error').textContent());
    must(!posts.length, 'nothing was sent anywhere');
    must(!problems.length, 'no errors in the browser ' + problems.join('\n'));
  } finally {
    await browser.close();
    server.close();
  }
})().catch(err => { console.error(err.message); process.exitCode = 1; });
