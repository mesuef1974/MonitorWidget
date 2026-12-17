// انزياح التخطيط عند التحميل الأول (تقييم 16/12 البند 4) على خادم الثوابت بتأخير مصطنع حتى يُرسم الهيكل قبل البيانات.
// يُقاس أمران: مجموع الانزياح كما يحسبه المتصفح، ومطابقة أماكن الهيكل لأماكن اللوحات (الأول وحده لا يرى عنصرًا استُبدل).
const { test, expect } = require('@playwright/test');

const real = page => page.waitForFunction(() => document.querySelector('#main > *') && !document.querySelector('#main > [data-sk]'));
const rects = page => page.evaluate(() => [...document.querySelectorAll('#main > *')].map(x => { const r = x.getBoundingClientRect(); return [r.x, r.y, r.width, r.height].map(Math.round); }));

async function setup(page) {
  await page.route('**/api/**', async r => { await new Promise(s => setTimeout(s, 250)); await r.continue().catch(() => { }); });
  await page.addInitScript(() => {
    window.__cls = 0;
    new PerformanceObserver(l => { for (const e of l.getEntries()) if (!e.hadRecentInput) window.__cls += e.value; }).observe({ type: 'layout-shift', buffered: true });
  });
}

for (const key of ['overview', 'ask', 'health', 'mem', 'gpu', 'procs', 'wsl', 'power', 'io', 'space', 'startup', 'automation', 'history', 'ctrl', 'dbx', 'net'])
  test(`التحميل الأول بلا انزياح، والهيكل في التحميل التالي بأماكن اللوحات: ${key}`, async ({ page }) => {
    await setup(page);
    await page.goto(`/#/${key}`); await real(page); await page.waitForTimeout(400);
    expect(await page.evaluate(() => window.__cls)).toBeLessThan(0.1);

    await page.reload();
    await page.waitForFunction(() => document.querySelector('#main > [data-sk]'));
    await page.evaluate(() => document.fonts.ready);
    const before = await rects(page);
    await real(page); await page.waitForTimeout(400);
    const after = await rects(page);
    expect(before.length).toBe(after.length);
    before.forEach((b, i) => b.forEach((v, j) => expect(Math.abs(v - after[i][j]), `لوحة ${i}: ${b} ثم ${after[i]}`).toBeLessThanOrEqual(8)));
    expect(await page.evaluate(() => window.__cls)).toBeLessThan(0.1);
  });

test('مؤشر «مباشر» بعرض واحد قبل التحميل وبعده وعند الخطأ: لا يلتفّ الشريط بسببه', async ({ page }) => {
  await page.goto('/#/overview'); await real(page); await page.evaluate(() => document.fonts.ready);
  const w = await page.evaluate(() => ['جارٍ التحميل…', 'مباشر · 00:00:00', 'مباشر · 11:11:11', 'تعذّر التحديث'].map(t => { document.querySelector('#liveTxt').textContent = t; return Math.round(document.querySelector('#live').getBoundingClientRect().width); }));
  expect(new Set(w).size, String(w)).toBe(1);
});

test('شكل محفوظ تالف أو بعرض آخر لا يُستعمل', async ({ page }) => {
  await setup(page);
  for (const bad of ['{', 'null', '{"overview":{"w":1366,"p":[[1,"x"]]}}', '{"overview":{"w":700,"p":[["panel",100]]}}']) {
    await page.goto('/#/overview'); await page.evaluate(v => localStorage.setItem('mw-v2-shape', v), bad);
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll('#main > [data-sk]').length === 6);
    await real(page);
  }
});
