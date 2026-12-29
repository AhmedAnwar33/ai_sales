# سياسة الأمان — Security Policy

## معمارية الدفاع متعدد الطبقات | Defense-in-Depth Architecture

يعتمد إطار **`ai_first_platform`** على 5 خطوط دفاع متكاملة لعزل بيانات الشركات وحماية الجلسات:

1. **نموذج الأدوار الثلاثة في PostgreSQL 16 | 3-Role PostgreSQL Isolation:**
   - `app_owner` (`DATABASE_OWNER_URL`): لتشغيل ترقيات Alembic DDL فقط.
   - `app_user` (`DATABASE_URL`, `NOSUPERUSER NOBYPASSRLS`): لجميع استعلامات التطبيق تحت `ENABLE + FORCE ROW LEVEL SECURITY`.
   - `app_admin` (`DATABASE_ADMIN_URL`): معزول حصراً للوحة الـ Superadmin (`/admin`).
2. **فحص الإقلاع الصارم في الإنتاج | Fail-Fast Production Preflight:**
   - في بيئتي `staging` و`production` ترفض الدالة `validate_runtime_security()` تشغيل الخادم إذا لم يكن `AUTH_ENFORCE_JWT=true`، أو كان `JWT_SECRET` ضعيفاً (< 32 حرفاً)، أو غاب `FERNET_MASTER_KEY`، أو بقيت كلمات مرور افتراضية.
3. **المصادقة وحماية الجلسات | Authentication & CSRF Protection:**
   - تجزئة كلمات المرور بخوارزمية **Argon2id**.
   - تدوير توكنات التحديث (`Rotating Refresh Tokens`) مع إلغاء العائلة كاملة عند كشف إعادة الاستخدام.
   - حماية **Double-Submit Cookie CSRF** (`CSRFMiddleware`) لجميع طلبات تعديل البيانات عبر المتصفح (`/app/*`, `/switch-org`, `/auth/logout`).
4. **تشفير الأسرار وصلاحيات السجلات | Vault & Record-Level Scope:**
   - تشفير مفاتيح وبيانات التكاملات الخارجية لكل شركة بـ **MultiFernet** (دعم تدوير المفاتيح بدون توقف).
   - تقييد رؤية المندوبين (`member`/`viewer`) بسجلاتهم فقط عبر `RecordScopePolicy` فوق عزل الـ RLS.
5. **أصول محلية 100% | Offline Vendored Assets:**
   - لا توجد استدعاءات CDN خارجية في الواجهات (`base.html`, `login.html`) لتسهيل تطبيق سياسات `Strict CSP`.

---

## الإبلاغ عن الثغرات | Reporting a Vulnerability

يرجى **عدم** فتح Issue عامة على GitHub لأي ثغرة أمنية؛ بل التواصل المباشر مع مسؤولي المستودع مع تفاصيل إعادة الإنتاج ليتم المعالجة والتحقق بشكل مسؤول.
