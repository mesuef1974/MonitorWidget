"""تعريب عناوين الأحداث عند العرض.

عناوين سجل MachineCare (ShellWatch وReaper وTaskHygiene وHealth وInstall) تُخزَّن بنصها الإنجليزي كما هو،
لأن insight.py يبحث فيها بنصها (candidates=0 killed=0 وmode=Apply). فالتعريب هنا عند القراءة وحدها،
فيشمل الأحداث القديمة أيضًا، وما لا تعرفه القواعد يبقى بنصه.
"""
import re

TIER_AR = {"daily": "اليومي", "weekly": "الأسبوعي", "monthly": "الشهري", "quarterly": "الفصلي"}


def _kill(m, verb):
    return f"{verb} {m['exe']} (PID {m['pid']}، عمرها {m['age']} دقيقة، أبوها {m['parent']})"


_RULES = [
    (re.compile(r"^BURST new=(?P<n>\d+) shells=(?P<s>\d+) conhost=(?P<c>\d+)"),
     lambda m: f"اندفاع طرفيات: {m['n']} جديدة، والمفتوحة {m['s']}، وconhost {m['c']}"),
    (re.compile(r"^heartbeat shells=(?P<s>\d+) conhost=(?P<c>\d+)"),
     lambda m: f"نبض المراقب: الطرفيات المفتوحة {m['s']}، وconhost {m['c']}"),
    (re.compile(r"^done: mode=(?P<mode>\w+) candidates=(?P<c>\d+) killed=(?P<k>\d+)"),
     lambda m: f"انتهى الكانس ({"تنفيذ" if m["mode"].lower() == "apply" else "تجربة"}): {m['c']} مرشّحة، أُنهي منها {m['k']}"),
    (re.compile(r"^KILLED (?P<exe>\S+) pid=(?P<pid>\d+) age=(?P<age>\d+)min parent=(?P<parent>\S+)"),
     lambda m: _kill(m, "أُنهيت")),
    (re.compile(r"^WOULD-KILL-BARE (?P<exe>\S+) pid=(?P<pid>\d+) age=(?P<age>\d+)min parent=(?P<parent>\S+)"),
     lambda m: _kill(m, "كانت ستُنهى (طرفية فارغة)")),
    (re.compile(r"^WOULD-KILL (?P<exe>\S+) pid=(?P<pid>\d+) age=(?P<age>\d+)min parent=(?P<parent>\S+)"),
     lambda m: _kill(m, "كانت ستُنهى")),
    (re.compile(r"^done: candidates=(?P<c>\d+) wrapped=(?P<w>\d+) errors=(?P<e>\d+) skippedElevated=(?P<s>\d+) dryRun=(?P<d>\w+)"),
     lambda m: f"انتهى ترتيب المهام{" (تجربة)" if m["d"].lower() == "true" else ""}: {m['c']} مرشّحة، غُلّفت {m['w']}، وأخطاء {m['e']}، وتُخطّيت {m['s']} مرتفعة"),
    (re.compile(r"^needs elevation, skipped: (?P<t>.+)$"), lambda m: f"تُخطّيت لأنها تحتاج صلاحية مسؤول: {m['t']}"),
    (re.compile(r"^wrapped headless: (?P<t>.+)$"), lambda m: f"غُلّفت لتعمل بلا نافذة: {m['t']}"),
    (re.compile(r"^would wrap: (?P<t>.+)$"), lambda m: f"كانت ستُغلَّف لتعمل بلا نافذة: {m['t']}"),
    (re.compile(r"^failed (?P<t>\S+)\s*:\s*Access is denied\.?$"), lambda m: f"تعذّر تعديل {m['t']}: رُفض الوصول"),
    (re.compile(r"^failed (?P<t>\S+)\s*:\s*(?P<e>.+)$"), lambda m: f"تعذّر تعديل {m['t']}: {m['e']}"),
    (re.compile(r"^registered (?P<t>.+)$"), lambda m: f"سُجّلت المهمة {m['t']}"),
    (re.compile(r"^weekly report written: (?P<p>\S+)(?: alerts=(?P<a>\d+))?"),
     lambda m: f"كُتب التقرير الأسبوعي{(' (تنبيهات ' + m['a'] + ')') if m['a'] else ''}: {m['p']}"),
    (re.compile(r"^policy: added rule (?P<r>\S+)"), lambda m: f"السياسة: أُضيفت القاعدة {m['r']}"),
    (re.compile(r"^policy: disabled (?P<r>\S+)(?: \((?P<why>.+)\))?"),
     lambda m: f"السياسة: عُطّلت القاعدة {m['r']}{(' (' + m['why'] + ')') if m['why'] else ''}"),
    (re.compile(r"^install complete; machinecare tasks registered: (?P<n>\d+)"), lambda m: f"اكتمل التثبيت: سُجّلت {m['n']} مهمة"),
    (re.compile(r"^install complete$"), lambda m: "اكتمل التثبيت"),
    (re.compile(r"^ALERT:\s*(?P<t>.+)$"), lambda m: f"تنبيه: {m['t']}"),
    (re.compile(r"^فشل في تنظيف (?P<tier>\w+)$"), lambda m: f"فشل في التنظيف {TIER_AR.get(m['tier'], m['tier'])}"),
]


def ar(title):
    """العنوان معرَّبًا إن طابق قاعدة معروفة، وإلا كما هو."""
    if not title:
        return title
    for rx, fn in _RULES:
        m = rx.match(title)
        if m:
            return fn(m)
    return title


def rows(rs, key="title"):
    """يعرّب العنوان في قائمة قواميس في مكانها ويعيدها."""
    for r in rs:
        if r.get(key):
            r[key] = ar(r[key])
    return rs
