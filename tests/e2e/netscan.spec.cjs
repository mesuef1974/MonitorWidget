// صفحة الشبكة، الدفعة ج (خادم الثوابت): طيف القنوات منحنى لكل شبكة في كل نطاق بمحور من اليسار إلى اليمين وملخص نصي،
// والازدحام يسمّي القناة المقترحة، والأمان يعرض الملاحظات والجداول الثلاثة، والمسح وفحص DNS يُرسلان بالزر وحده.
const { test, expect } = require('@playwright/test');

const ready = page => page.waitForFunction(() => document.querySelector('#main .panel'));
const box = (page, name) => page.locator('.panel').filter({ has: page.getByRole('heading', { name, exact: true }) });

test('صفحة الشبكة: طيف القنوات والازدحام والشبكات المجاورة', async ({ page }) => {
  await page.goto('/#/net'); await ready(page);
  const air = box(page, 'المحيط وطيف القنوات');
  await expect(air.locator('.spec')).toHaveCount(2);                       // 5 GHz و2.4 GHz
  await expect(air.locator('.spec').first()).toHaveAttribute('dir', 'ltr');
  await expect(air.locator('.spec svg path')).toHaveCount(8);              // ثماني شبكات بعد جمع الراديو الافتراضي
  await expect(air.locator('.spec svg').first()).toHaveAttribute('aria-label', /طيف نطاق 5 GHz/);
  await expect(air.locator('.spec .sl.mine')).toHaveCount(1);
  const c = box(page, 'ازدحام القنوات');
  await expect(c).toContainText('155');
  await expect(c.locator('.tag.ok')).toHaveText('مقترحة');
  const n = box(page, 'الشبكات المجاورة');
  await expect(n.locator('tbody tr')).toHaveCount(8);
  await expect(n.locator('tbody tr').first()).toContainText('متصل');
  await expect(n.locator('.tag.bad')).toContainText('مفتوحة');
});

test('صفحة الشبكة: الأمان يعرض الملاحظات والجداول، والزرّان يرسلان', async ({ page }) => {
  const posts = [];
  for (const r of ['**/api/net-scan', '**/api/net-sec']) {
    await page.route(r, route => {
      if (route.request().method() === 'POST') { posts.push(new URL(route.request().url()).pathname); return route.fulfill({ json: { ok: true } }); }
      return route.continue();
    });
  }
  await page.goto('/#/net'); await ready(page);
  const s = box(page, 'فحص الأمان');
  await expect(s.locator('.list .li').first()).toContainText('انتبه');
  await expect(s).toContainText('PostgreSQL');
  await expect(s.locator('.pill-row .tag.ok').first()).toContainText('يعمل');
  await expect(box(page, 'الشبكات المحفوظة').locator('tbody tr')).toHaveCount(3);
  await expect(box(page, 'الشبكات المحفوظة').locator('.tag.warn')).toHaveText('خطر');
  await expect(box(page, 'الأجهزة على الشبكة').locator('tbody tr')).toHaveCount(3);
  await expect(box(page, 'المنافذ المفتوحة للشبكة')).toContainText('postgres.exe');
  await expect(box(page, 'المنافذ المفتوحة للشبكة')).not.toContainText('47832');
  await s.locator('[data-netsec]').click();
  await box(page, 'المحيط وطيف القنوات').locator('[data-netscan]').click();
  await expect.poll(() => posts.sort().join()).toBe('/api/net-scan,/api/net-sec');
});

test('صفحة الشبكة، الدفعة د: سجلّ الانقطاعات والاستهلاك اليومي', async ({ page }) => {
  await page.goto('/#/net'); await ready(page);
  const o = box(page, 'سجلّ الانقطاعات');
  await expect(o.locator('tbody tr')).toHaveCount(1);
  await expect(o.locator('tbody tr').first()).toContainText('4 دقائق');
  const u = box(page, 'استهلاك البيانات اليومي');
  await expect(u.locator('tbody tr')).toHaveCount(14);
  await expect(u.locator('tbody tr').first()).toContainText('اليوم');   // الأحدث أولًا
  await expect(u.locator('tbody tr').first()).toContainText('4.32 GB');
  await expect(u).toContainText('لا الشبكة كلها');
});
