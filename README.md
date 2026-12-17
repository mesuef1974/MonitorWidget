# مرصد الجهاز (MonitorWidget)

ويدجت وتطبيق محلي لمراقبة جهاز Windows وتنظيفه. الخادم Python بالمكتبة القياسية على `127.0.0.1:47832`، واللوحة صفحة واحدة بالعربية (`web/index.html`)، والويدجت WPF عبر PowerShell.

أداة شخصية مبنية لجهاز صاحبها: لا مثبّت جاهز، وبعض الوظائف تعتمد على سياسة تنظيف ومهام مجدولة خارج المستودع. الكود منشور للاطلاع وإعادة الاستعمال.

## المكونات
| الملف | الدور |
| --- | --- |
| `agent.py` | أعمال الخلفية والمجدول وحارس الخادم |
| `server.py` و`routes_*.py` | الخادم المحلي وواجهات `/api/*` |
| `collector.py` و`db.py` | جمع القياسات وقاعدة SQLite |
| `widget.ps1` | ويدجت سطح المكتب |
| `web/` | اللوحة وأنماطها ([التفاصيل](web/README.md)) |
| `deploy_protected.ps1` | النشر المحمي إلى ProgramData |
| `tests/` | الاختبارات |

## المتطلبات
- Windows 64 بت وPython 3.12 أو أحدث.
- PowerShell 7 للويدجت وفحوص Pester، وNode.js لفحص الصفحات.
- مكتبة SQLite خاصة مثبّتة البصمة، يجلبها `tests/fetch_sqlite.py` إلى `runtime/sqlite`.

## التجربة والاختبار
معاينة الواجهة ببيانات ثابتة، بلا خادم حيّ ولا أيّ تغيير في الجهاز، ثم افتح http://127.0.0.1:47910/:

```
python tests/web_fixture_server.py 47910
```

الاختبارات:

```
python -X utf8 -B tests/fetch_sqlite.py
python tests/check_all.py
pwsh -NoProfile -File tests/pester_check.ps1
cd tests/e2e && npm ci && npx playwright install chromium && npx playwright test
```

## النشر
`deploy_protected.ps1` ينشر ما دُمج في `origin/main` وحده، وينسخ الكود والمفسّر إلى مجلد لا يكتبه المستخدم العادي، ويعدّل المهام المجدولة بطلب UAC واحد. التراجع: `deploy_protected.ps1 -Rollback`. اقرأ السكربت قبل تشغيله: فهو يفترض مهام MonitorWidget المسجَّلة على جهاز صاحبه.

الخلفية تعمل بصلاحية مسؤول؛ اقرأ [سياسة الأمان](SECURITY.md) قبل التشغيل.

## سير العمل
- الفرع `main` محمي: تغييرات عبر Pull Request فقط، مع نجاح CI.
- فروع قصيرة العمر: `feat/…`، `fix/…`، `chore/…`؛ رسائل commit بنمط Conventional Commits.
- الدمج بـ squash للحفاظ على تاريخ خطّي. الإصدارات بوسوم `vYYYY.MM.N`.
- لا تُرفع الأسرار (`.token`) ولا حالة التشغيل (قواعد البيانات، السجلات، الإعدادات) — انظر `.gitignore`.

## الرخصة
الكود برخصة [MIT](LICENSE). الخطوط المضمَّنة (Amiri وEl Messiri وOutfit وZain) برخصة SIL Open Font License 1.1، ونصوصها في `assets/fonts/OFL-*.txt`.
