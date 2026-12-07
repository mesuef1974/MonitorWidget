// البنود المنخفضة للواجهة من مراجعة 07/12/2026 (خادم الثوابت): «وأقدم منها» من العدد الكلي لا من القائمة المقطوعة عند 50،
// وأزرار الشبكة تُعطَّل فور النقر ولا تُرسل مرتين، وطلب كشف خطة الالتزام لا يعيش بعد أول تحميل (لا قفزة لاحقة)،
// والنصوص العربية: أخطاء فحص التسريع وما تعذّرت قراءته، ومصادر الأحداث ومستويات التنظيف في «السجل»، وحالة المهمة المقطوعة.
const { test, expect } = require('@playwright/test');
const fs = require('fs');
const path = require('path');

const FIX = path.join(__dirname, '..', 'fixtures', 'api');
const fixture = name => JSON.parse(fs.readFileSync(path.join(FIX, name + '.json'), 'utf8'));
const ready = page => page.waitForFunction(() => document.querySelector('#main .panel'));
const box = (page, name) => page.locator('#main .panel').filter({ has: page.getByRole('heading', { name, exact: true }) });

test('«وأقدم منها» يحسب من العدد الكلي للانقطاعات لا من الخمسين المرسلة', async ({ page }) => {
  const net = fixture('net'), o = net.outageList[0];
  net.outageList = Array.from({ length: 50 }, (_, i) => ({ ...o, start: o.start - i * 3600, end: o.end - i * 3600, ongoing: false }));
  net.outages = 73;
  await page.route('**/api/net?*', r => r.fulfill({ json: net }));
  await page.goto('/#/net'); await ready(page);
  const b = box(page, 'سجلّ الانقطاعات');
  await expect(b.locator('tbody tr')).toHaveCount(20);
  await expect(b.locator('.note')).toHaveText('وأقدم منها 53 انقطاعًا.');
});

test('زر فحص التسريع يُعطَّل فور النقر ولا يُرسل مرتين، ويعود بعد الانتهاء؛ ورفض الخادم بالعربية', async ({ page }) => {
  let posts = 0, release, mode = 'ok';
  const held = new Promise(r => { release = r; });
  await page.route('**/api/net-audit', async route => {
    if (route.request().method() !== 'POST') return route.continue();
    posts++;
    if (mode === 'busy') return route.fulfill({ status: 409, json: { error: 'net audit already running' } });
    await held; return route.fulfill({ json: { ok: true } });
  });
  await page.goto('/#/net'); await ready(page);
  const btn = box(page, 'فحص التسريع').locator('[data-netaudit]');
  await expect(btn).toBeEnabled();
  await btn.evaluate(b => { b.click(); b.click(); });
  await expect(btn).toBeDisabled();
  await page.waitForTimeout(300);
  expect(posts).toBe(1);
  release();
  await expect(btn).toBeEnabled({ timeout: 10000 });
  expect(await btn.getAttribute('data-busy')).toBeNull();
  mode = 'busy';
  await btn.click();
  await expect(page.locator('#toasts .toast.bad').last()).toHaveText('تعذّر: فحص التسريع يعمل الآن');
  await expect(btn).toBeEnabled();
  expect(posts).toBe(2);
});

test('فحص التسريع: ما تعذّرت قراءته بالعربية، والمعرّف المجهول معزول الاتجاه', async ({ page }) => {
  const a = fixture('net-audit'); a.unavailable = ['wlanPower', 'bits', 'zz'];
  await page.route('**/api/net-audit', r => r.request().method() === 'GET' ? r.fulfill({ json: a }) : r.continue());
  await page.goto('/#/net'); await ready(page);
  const note = box(page, 'فحص التسريع').locator('p.note', { hasText: 'تعذّرت قراءة' });
  await expect(note).toContainText('وضع توفير طاقة الواي فاي');
  await expect(note).toContainText('مهام النقل في الخلفية');
  await expect(note).not.toContainText('wlanPower');
  await expect(note.locator('bdi[dir="ltr"]')).toHaveText('zz');
});

test('طلب كشف الخطة لا يعيش بعد أول تحميل: فشل خريطة الالتزام ثم نجاحها لا يقفز بالصفحة', async ({ page }) => {
  const fail = r => r.fulfill({ status: 500, json: { error: 'x' } });
  await page.route('**/api/commit-map', fail);
  await page.goto('/#/mem?plan=1'); await ready(page);
  await expect(page.locator('#main')).toContainText('تعذّر تجميع الالتزام');
  await page.locator('#boost').click();                                                  // وهو في «الذاكرة» والخطة غائبة: إشعار لا طلب معلّق
  await expect(page.locator('#toasts .toast.bad').last()).toHaveText('تعذّر تجميع خطة الالتزام الآن');
  await page.unroute('**/api/commit-map', fail);
  const y0 = await page.evaluate(() => scrollY);
  await page.locator('#main [data-range]').first().click();                              // تحديث لاحق ينجح فيه التجميع
  await expect(page.locator('#commitPlan')).toHaveCount(1);
  await page.waitForTimeout(300);
  expect(await page.evaluate(() => scrollY)).toBe(y0);
  expect(await page.evaluate(() => !!document.activeElement?.closest('#commitPlan'))).toBe(false);
});

test('«السجل»: مصادر الأحداث ومستويات التنظيف بالعربية، وبلاطة تنظيفات الذاكرة تغيب بلا تنظيفات', async ({ page }) => {
  const ev = fixture('events');
  ev.rows = [{ ...ev.rows[0], source: 'self', title: 'المرصد يتجاوز ميزانيته' }, { ...ev.rows[0], source: 'widget', title: 'أُعيد تشغيل الويدجت' }, ...ev.rows.slice(1)];
  const h = fixture('history'); h.kpi = { ...h.kpi, trims: 0, trimFreedMB: 0 };
  await page.route('**/api/events?*', r => r.fulfill({ json: ev }));
  await page.route('**/api/history?*', r => r.fulfill({ json: h }));
  await page.goto('/#/history'); await ready(page);
  const evs = box(page, 'الأحداث');
  await expect(evs.locator('.li .tag').nth(0)).toHaveText('المرصد');
  await expect(evs.locator('.li .tag').nth(1)).toHaveText('الويدجت');
  await expect(evs).not.toContainText('self');
  const runs = box(page, 'جولات التنظيف');
  await expect(runs).not.toContainText(/daily|weekly|monthly/);
  await expect(runs.locator('tbody')).toContainText(/يومي|أسبوعي|شهري/);
  await expect(box(page, 'الملخص')).not.toContainText('تنظيفات الذاكرة');
});

test('المهام الخلفية: الحالة بالعربية، والمقطوعة بتوقف الوكيل تحذير لا فشل', async ({ page }) => {
  const j = fixture('jobs');
  j.jobs[0] = { ...j.jobs[0], last_status: 'interrupted' };
  j.jobs[1] = { ...j.jobs[1], last_status: 'slow' };
  await page.route('**/api/jobs', r => r.fulfill({ json: j }));
  await page.goto('/#/automation');
  await page.waitForFunction(() => document.querySelector('#main [data-job]'));
  const rows = box(page, 'المهام الخلفية').locator('tbody tr');
  await expect(rows.nth(0).locator('.tag.warn')).toHaveText('انقطع');
  await expect(rows.nth(1).locator('.tag.warn')).toHaveText('بطيء');
  await expect(rows.nth(2).locator('.tag.ok')).toHaveText('سليم');
  await expect(box(page, 'المهام الخلفية')).not.toContainText(/interrupted|slow|\bok\b/);
});
