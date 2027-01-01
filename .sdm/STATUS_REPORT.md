# تقرير حالة المشروع وخارطة التشغيل الحقيقي — Project Status Report (`ai_first_platform` — `v1.8.0`)

- **تاريخ التدقيق | Audit Timestamp:** `2027-01-01T16:00:00+02:00`
- **الهدف القريب المعتمد | Target Goal:** **التركيز الكامل على تفكيك وتقوية `modules/ai_sales` وتشغيل الحملات التجارية الحقيقية فوق إطار العمل المستقر (`v1.8.0`)**
- **الإصدار | Release:** **`v1.8.0`** (إغلاق المراحل 0–6 + الموجات 1–3 + حزمة الجاهزية الإنتاجية والإشعارات والأخطاء الموحّدة)
- **الحكم التنفيذي الصادق | Honest Executive Verdict:**
  - **جاهز تماماً لإطلاق أول حملة بريدية/تجارية منضبطة (`v1.8.0`):** اكتمل إطار العمل الأساسي بنضج عالٍ مع جميع متطلبات التشغيل التجاري الحقيقي: رابط إلغاء اشتراك بنقرة واحدة موقّع بـ `HMAC-SHA256` (RFC 8058 + PDPL فوري)، دعم `SMTP_SSL` (منفذ 465) وخيوط الردود (`In-Reply-To`/`References`)، محدد محاولات الدخول المشترك في PostgreSQL عبر عدة عمّال (`auth_login_attempts`)، نسخ احتياطي واستعادة `pg_dump`/`pg_restore` من الـ CLI وواجهة `/web/database/manager`، تجربة أخطاء موحّدة (صفحة HTML مصممة لكل أخطاء المتصفح `4xx`/`422`/`500` + حوار HTMX + معرّف `ERR-*`)، ونظام إشعارات داخلية حي معزول بـ `FORCE RLS` (`core_notifications` + جرس الشريط العلوي 🔔 + Toasts + ربط `EventBus`).
  - **الأولوية التالية المعتمدة (`v1.9.0`):** تفكيك الملفات الضخمة داخل `modules/ai_sales` (`service.py`, `studio_service.py`, `adapters.py`, `workers.py`) ورفع تغطيتها وجودة الحملات التجارية الحقيقية.

---

## 1) بوابة الجودة والتحقق الحي (`v1.8.0`)

| الفحص | الأمر المنفَّذ | النتيجة | المقياس / الدليل |
| :--- | :--- | :--- | :--- |
| Linting (`ruff`) | `make lint` | `PASS` (exit `0`) | `0` أخطاء عبر `framework modules cli tests migrations` |
| Type Checking (`mypy`) | `make typecheck` | `PASS` (exit `0`) | `0` أخطاء عبر `93` ملفاً مصدرياً |
| Architecture Contracts (`import-linter`) | `make imports` | `PASS` (exit `0`) | `3/3` عقود محفوظة (`154` ملفاً، `854` اعتمادية، `0` كسر) |
| Test Suite + Coverage (`pytest-cov`) | `make test-cov` | `PASS` (exit `0`) | **`99 passed`**, `0 failed`, `0 skipped` خلال `129.91s` — التغطية الإجمالية **`80%`** (`10,275` سطراً) — السجل: [`.sdm/evidence/20270101-v180-make-check-cov.log`](./evidence/20270101-v180-make-check-cov.log) |
| Local Pilot Readiness (`aifw pilot-check`) | `.venv/bin/aifw -c aifw.conf pilot-check` | `PASS` (exit `0`) | `PostgreSQL 16.16`, `pgvector=True`, `runtime_role=ai_first_dev_user (NOBYPASSRLS)`, **`26 FORCE RLS tables`**, `alembic_up_to_date=True` (`0007_v18_notif_rate_limit`) |
| Live App + Chrome Beta E2E | `aifw -c aifw.conf server` + Chrome Beta | `PASS` | جرس الإشعارات 🔔 (عزل RLS حي بين `demo` [3] و`branch-riyadh` [2]) + صفحة الخطأ HTML (`ERR-*`) بدل JSON الخام + `Ctrl+K` مترجم 100% (`21` أمراً، `0` مفاتيح خام) + نموذج `pg_dump` في `/web/database/manager` |

---

## 2) مصفوفة الحالة الحقيقية للمكوّنات (Zero-Assumption Evidence Matrix)

| المكوّن | الحالة الحقيقية | الدليل / الملاحظة الدقيقة |
| :--- | :--- | :--- |
| **1. النواة، `aifw.conf`، مدير القواعد، والنسخ الاحتياطي (`db-backup`/`db-restore`)** | `VERIFIED_WORKING` | قاعدة واحدة نشطة لكل خادم، `db-list/create/backup/restore/drop/upgrade` + منح `NOBYPASSRLS` تلقائي + اختبار `pg_dump` فعلي |
| **2. الأمان (`FORCE RLS` 26 جدولاً، `PG Multi-Worker RateLimit`, `CSRF`, `SSRF`, `PyCasbin`)** | `VERIFIED_WORKING` | اختبار عاملين مستقلين على `auth_login_attempts` + `FORCE RLS` على `core_notifications` + `POST /switch-org` بـ CSRF |
| **3. معالج الأخطاء الموحّد (`Error Page` + `Error Wizard` + `ERR-*`)** | `VERIFIED_WORKING` | تفاوض محتوى ذكي: صفحة HTML مصمّمة لطلبات المتصفح (`403`/`422`/`500`) + JSON/`HX-Trigger` لـ API/HTMX + لقطة حية من Chrome Beta |
| **4. نظام الإشعارات الداخلية (`core_notifications` + جرس 🔔 + `EventBus` + Toasts)** | `VERIFIED_WORKING` | عزل RLS مختبر + ربط تلقائي بـ 7 أحداث + REST API `/api/v1/notifications/*` + تحقق حي في Chrome Beta |
| **5. الواجهات التصريحية (`Form/List/Kanban`, شروط الحقول, `Ctrl+K`, `AI Copilot`)** | `VERIFIED_WORKING` | 0 مفاتيح غير مترجمة في `Ctrl+K` + مساعد ذكي فاهم للسجل + تصدير CSV وتجميع وترتيب الأعمدة |
| **6. `ai_sales` (RFC 8058 Unsubscribe + `SMTP_SSL 465` + Threading + 4 عمّال خلفية)** | `VERIFIED_WORKING` | `/public/ai-sales/unsubscribe/{token}` بـ HMAC-SHA256 + تسجيل فوري في `mod_ai_sales_pdpl_registry` + `In-Reply-To`/`References` |
| **7. التكاملات التجارية (`Odoo 19` ثنائي، `HubSpot Push`، `WhatsApp HMAC Fail-Closed`)** | `VERIFIED_WORKING` | محقّق آلياً عبر `test_stage4_commercial_integrations.py` و`test_stage5_prelaunch_hardening.py` |
| **8. `Docker Compose` و`Dockerfile` (WeasyPrint + Babel)** | `STATICALLY_PRESENT_UNVERIFIED` | جاهز؛ التحقق الحي يتطلب صلاحية `/var/run/docker.sock` |
| **9. GitHub Actions CI (`.github/workflows/ci.yml`)** | `LOCAL_ONLY_BY_USER_CHOICE` | المستودع محلي بدون remote بناءً على اختيار المستخدم |
