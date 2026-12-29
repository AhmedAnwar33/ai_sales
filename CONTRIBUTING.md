# دليل المساهمة للفريق والمصدر المفتوح — Contributing Guide

مرحباً بك في **`ai_first_platform`**. لضمان بقاء الإطار سريعاً، آمناً، ونظيفاً مع توسّع فريق العمل، تلتزم كل مساهمة (PR / Commit) بالقواعد الخمس التالية المفروضة آلياً في الـ CI:

---

## القواعد المعمارية غير القابلة للتفاوض | Non-Negotiable Architecture Rules

1. **تفعيل `FORCE RLS` على كل جدول خاص بالمستأجرين | Zero-Trust `FORCE RLS`:**
   - كل جدول يحتوي بيانات شركات يجب أن يرث `TenantMixin` ويُفعّل `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY` + سياسة `tenant_isolation` في ملف الترحيل (Alembic).
   - يفشل اختبار الحارس `test_ci_rls_coverage_guard_enforces_force_rls_on_all_tenant_tables` فوراً عند نسيان أي جدول.
2. **احترام حدود الطبقات الـ 7 (`import-linter`) | Strict 7-Layer Boundaries:**
   - تبقى `framework.kernel` نواة Python نقية 100% (لا تستورد FastAPI ولا SQLAlchemy).
   - يُمنع منعاً باتاً استيراد أي ملف من `modules.*` داخل `framework.*` (الربط يتم حصراً عبر `pluggy` hooks).
   - اتجاه الاعتمادية أحادي: `web → ai → templates → i18n → security → runtime → kernel`.
3. **قاعدة الترجمة الصافية (Babel `.po`/`.mo` فقط) | Strict i18n Catalog Rule:**
   - يُمنع كتابة نصوص عربية/إنجليزية شرطية داخل القوالب (`if locale == 'ar' else ...`).
   - كل نص واجهة يُضاف كمفتاح داخل `locales/{ar,en}/LC_MESSAGES/messages.po` ويُترجم عبر `_('key')` ثم يُجمع بـ `.venv/bin/pybabel compile` (محمي باختبار `test_zero_inline_locale_ternaries_and_zero_external_cdns_in_templates`).
4. **صفر اعتماديات CDN خارجية وحماية CSRF | Offline Vendored Assets & CSRF:**
   - جميع ملفات JS/CSS/Icons تُستضاف محلياً تحت `themes/tabler_rtl/static/vendor/`.
   - جميع طلبات `POST` المعتمدة على الكوكيز محمية بـ `CSRFMiddleware` (Double-Submit Cookie).
5. **بوابة الجودة الكاملة قبل الدمج | Mandatory Quality Gate (`make check`):**
   - يجب نجاح `make check` بصفر أخطاء (`ruff C901<=15` + `mypy` + `lint-imports` + `pytest -v`).

---

## إنشاء وحدة أعمال جديدة | Scaffolding a New Business Module

```bash
.venv/bin/aifw new-module my_app --title-ar "تطبيقي" --title-en "My App" --path my-app
.venv/bin/aifw db-upgrade
make check
```

راجع الدليل الكامل في [`DEVELOPER_GUIDE.md`](./DEVELOPER_GUIDE.md).
