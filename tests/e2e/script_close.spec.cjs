// خطة الالتزام (دراسة 16/12/2026): السكربت الكبير خطوة بزر واحد وتأكيد واحد يعرض العدد والحجم وهل يعمل الآن،
// والإلغاء لا يرسل شيئًا، والطلب يحمل المفتاح وما رآه المالك، ولا إغلاق قبل رمز التأكيد من الخادم.
const { test, expect } = require('@playwright/test');

test('إغلاق سكربت من الخطة: تأكيد واحد ثم طلب بما عُرض', async ({ page }) => {
  const sent = [];
  await page.route('**/api/script-close', r => {
    const b = JSON.parse(r.request().postData()); sent.push(b);
    return b.confirm ? r.fulfill({ json: { ok: true, closed: 61, freedMB: 18300, remaining: 0, error: null, name: 'scan.py' } })
      : r.fulfill({ status: 428, json: { error: 'confirm_required', confirm: 'tok' } });
  });
  await page.goto('/#/mem');
  const plan = page.locator('#commitPlan');
  await expect(plan).toContainText('85%');
  await expect(plan).toContainText('61 عملية');
  await expect(plan).toContainText('يعمل الآن');
  const btn = plan.locator('[data-scriptclose]');
  await btn.click();
  const dlg = page.locator('dialog[open], [role="dialog"], [role="alertdialog"]').filter({ hasText: 'إغلاق السكربت scan.py' });
  await expect(dlg).toContainText('61 عملية');
  await expect(dlg).toContainText('يعمل الآن');
  await dlg.getByRole('button', { name: 'إلغاء' }).click();
  expect(sent).toEqual([]);
  await btn.click();
  await dlg.getByRole('button', { name: 'أغلق السكربت' }).click();
  await expect(page.getByText('أُغلق scan.py')).toBeVisible();
  expect(sent.map(b => b.confirm)).toEqual([undefined, 'tok']);
  expect(sent[1]).toMatchObject({ key: 'c:\\temp\\claude\\s\\1\\scan.py', seen: [{ pid: 901, created: '134000000000000000' }] });
});
