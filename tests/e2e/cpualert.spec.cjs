// إنذار المعالج في صفحة «العمليات»: النص الكامل مع المُطلِق يظهر في رأس اللوحة ويلتفّ في العرض الضيق بلا تمدّد أفقي.
const { test, expect } = require('@playwright/test');
const TEXT = 'المعالج: pwsh.exe يستهلك 8.3 نواة (أطلقه Codex)';

test('النص يظهر كاملًا داخل اللوحة في العرضين', async ({ page }) => {
  await page.route('**/api/cpu', async route => {
    const res = await route.fetch(), body = await res.json();
    body.alert = { ...body.alert, name: 'pwsh.exe', by: 'Codex', text: TEXT }; await route.fulfill({ response: res, json: body });
  });
  for (const width of [1400, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto('/#/procs');
    const tag = page.locator('#main .ph .tag', { hasText: TEXT });
    await expect(tag).toBeVisible({ timeout: 30000 });
    const over = await tag.evaluate(el => { const t = el.getBoundingClientRect(), p = el.closest('.panel').getBoundingClientRect(); return Math.max(p.left - t.left, t.right - p.right); });
    expect(over, `عرض ${width}`).toBeLessThanOrEqual(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(1);
  }
});
