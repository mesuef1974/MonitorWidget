// لوحة «مجلدات كبيرة خاملة» (نواقص التنظيف 16/12/2026) على خادم الثوابت: عرض فقط بلا زر حذف، وزر الفحص يرسل idle وحده،
// وغياب الحقل من خادم أقدم لا يكسر الصفحة؛ ونوع نسخ ميزان بمفتاح تلقائي مطفأ واسمه العربي في حوار التأكيد.
const { test, expect } = require('@playwright/test');
const panel = page => page.locator('#main .panel').filter({ has: page.getByRole('heading', { name: 'مجلدات كبيرة خاملة', exact: true }) });

async function withIdle(page, change) {
  await page.route('**/api/space', async route => {
    if (route.request().method() !== 'GET') return route.continue();
    const res = await route.fetch(), body = await res.json(); change(body); await route.fulfill({ response: res, json: body });
  });
}

test('الصفوف وزر الفحص، ولا زر حذف ولا تمدّد أفقي', async ({ page }) => {
  const posts = [];
  page.on('request', r => { if (r.method() === 'POST' && r.url().endsWith('/api/space')) posts.push(JSON.parse(r.postData()).action); });
  for (const width of [1400, 700]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/#/space');
    await expect(panel(page).locator('tbody tr')).toHaveCount(3, { timeout: 30000 });
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  }
  await expect(panel(page)).toContainText('لم يتغيّر فيها ملف منذ 30 يومًا');
  await expect(panel(page).locator('button')).toHaveCount(1);
  await panel(page).getByRole('button', { name: 'افحص الآن' }).click();
  await expect(page.getByText('بدأ فحص المجلدات الخاملة')).toBeVisible();
  expect(posts).toEqual(['idle']);
});

test('قبل أول فحص، وأثناءه، ومع خادم لا يعرف الحقل', async ({ page }) => {
  let idle = { busy: true, days: 30, minGB: 1, data: null };
  await withIdle(page, b => { if (idle) b.idle = idle; else delete b.idle; });
  await page.goto('/#/space');
  await expect(panel(page).getByRole('button')).toBeDisabled({ timeout: 30000 });
  idle = null;
  await page.reload();
  await expect(page.locator('#main .panel').filter({ hasText: 'آخر عمليات التنظيف' }).first()).toBeVisible({ timeout: 30000 });
  await expect(panel(page)).toHaveCount(0);
});

test('نسخ ميزان: تلقائي مطفأ، والتأكيد بالاسم العربي', async ({ page }) => {
  await page.route('**/api/space-preview*', r => r.fulfill({ json: { state: 'done', dirs: 0, files: 38, mb: 6708.5, elapsed: 1, res: { ok: true, dry: true, mb: 6708.5, files: 38, skipped: 0 } } }));
  await page.goto('/#/space');
  const cell = page.locator('#main td[data-fa="sp-maestrobak"]');
  await expect(cell.locator('[data-sp="auto"]')).toHaveAttribute('aria-checked', 'false', { timeout: 30000 });
  await cell.locator('button[data-sp="preview"]').click();
  await cell.locator('button[data-sp="clean"]').click();
  await expect(page.getByRole('dialog')).toContainText('تنظيف «نسخ ميزان اليومية (maestro)» الآن');
});
