// صفحة الشبكة، الدفعة ب (خادم الثوابت): المُشخِّص يعرض الحكم وحلقات السلسلة وزر الإصلاح المقترح، ولوحة الصيانة تعرض
// الأنواع الأربعة بمفاتيحها؛ الإجراء لا يُرسل إلا بعد التأكيد، والنوع المعطّل لا يُنفَّذ. لا تشغيل فعلي هنا (POST مستبدل).
const { test, expect } = require('@playwright/test');

const ready = page => page.waitForFunction(() => document.querySelector('#main .panel'));
const box = (page, name) => page.locator('.panel').filter({ has: page.getByRole('heading', { name, exact: true }) });

test('صفحة الشبكة: المُشخِّص يعرض الحكم والحلقات وزر الإصلاح المقترح', async ({ page }) => {
  await page.goto('/#/net'); await ready(page);
  const d = box(page, 'المُشخِّص');
  await expect(d.locator('.tag.bad').first()).toContainText('لا يعمل والحزم تمر');
  await expect(d.locator('.list .li')).toHaveCount(4);
  await expect(d.locator('.list .li').nth(2)).toContainText('192.168.100.1');
  await expect(d.locator('[data-netfix="dns"]')).toHaveText('مسح ذاكرة DNS');
  await expect(d.locator('[data-netdiag]')).toHaveText('شخّص مرة أخرى');
});

test('صفحة الشبكة: الصيانة بتأكيد، والإلغاء لا يرسل شيئًا، والمعطّل لا يُنفَّذ', async ({ page }) => {
  const posts = [];
  await page.route('**/api/net-maint', route => { posts.push(JSON.parse(route.request().postData() || '{}')); return route.fulfill({ json: { ok: true } }); });
  await page.goto('/#/net'); await ready(page);
  const m = box(page, 'الصيانة');
  await expect(m.locator('.list .li')).toHaveCount(4);
  await expect(m).toContainText('آخر إجراء');
  await expect(m).toContainText('214 مدخلًا');
  await expect(m.locator('[data-netsw="reset"]')).toHaveAttribute('aria-checked', 'false');
  await expect(m.locator('button[data-netfix="reset"]')).toBeDisabled();
  await m.locator('button[data-netfix="adapter"]').click();
  const dlg = page.locator('dialog.dlg');
  await expect(dlg).toContainText('ينقطع الاتصال');
  await expect(dlg.locator('button[value="no"]')).toBeFocused();   // الفعل القاطع يبدأ والتركيز على «إلغاء»
  await dlg.locator('button[value="no"]').click();
  expect(posts).toEqual([]);
  await m.locator('button[data-netfix="dns"]').click();
  await page.locator('dialog.dlg button[value="yes"]').click();
  await expect.poll(() => posts.length).toBe(1);
  expect(posts[0]).toEqual({ kind: 'dns' });
});
