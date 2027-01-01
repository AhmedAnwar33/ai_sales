# دليل المطور والمرجع الرسمي — AI-First Application Platform (`v1.7.0`)
# Official Developer & Architecture Handbook

هذا الدليل هو المرجع الهندسي الشامل لفريق التطوير (ولأي مطور ينضم للمشروع أو يستخدمه كمصدر مفتوح) لفهم البنية الأساسية، قواعد الأمان، وطريقة بناء الوحدات والوكلاء والأتمتة فوق الإطار.

---

## 1. البنية المعمارية ذات الـ 7 طبقات (7-Layer Composable Architecture)

تُفرض حدود الاعتماديات آلياً في كل اختبار عبر **`import-linter`** (`pyproject.toml`) بـ **0 دورات اعتمادية (Circular Dependencies)**:

```text
framework.web        ← واجهات FastAPI REST/Web/HTMX، المصادقة، لوحة /admin، Error Wizard
   ↓
framework.ai         ← LiteLLM، LangGraph HITL، Hybrid RAG، MCPServer، AutomationEngine، Scheduler
   ↓
framework.templates  ← Jinja2 Dual Engine (UI autoescape / Prompts raw) + DocumentService (WeasyPrint PDF/Email)
   ↓
framework.i18n       ← Babel i18n (ar RTL / en LTR)، LocaleMiddleware، تنسيق التواريخ والعملات
   ↓
framework.security   ← Argon2id، JWT + Rotating Refresh، PyCasbin RBAC، MultiFernet Vault، RecordScopePolicy
   ↓
framework.runtime    ← Settings Fail-Fast، 3-Role PostgreSQL RLS، fields.py، Chatter، Sequences، SavedFilters
   ↓
framework.kernel     ← نواة Python نقية 100% (Manifests، ActionRegistry، MenuRegistry، ViewRegistry، WidgetRegistry، EventBus، ModuleLoader)
```

> **القاعدة الذهبية:** لا يجوز لأي ملف داخل `framework/` استيراد أي ملف من `modules/`. جميع وحدات الأعمال (`modules/*`) تتصل بالنواة حصراً عبر **`pluggy` hooks** وملف `module.toml`.

---

## 2. نموذج الأمان وعزل البيانات (Zero-Trust 3-Role FORCE RLS + Record Scope)

1. **ثلاثة أدوار في PostgreSQL 16:**
   - `DATABASE_OWNER_URL` (`app_owner`): لتشغيل ترقيات Alembic DDL فقط.
   - `DATABASE_URL` (`app_user` — `NOSUPERUSER NOBYPASSRLS`): لجميع استعلامات التطبيق في وقت التشغيل.
   - `DATABASE_ADMIN_URL` (`app_admin`): معزول تماماً للوحة `/admin` (لـ Superadmin فقط).
2. **العزل على مستوى قاعدة البيانات (`FORCE RLS`):**
   - كل معاملة مستأجر تُفتح عبر `async with tenant_transaction(org_id, session_factory) as session:` الذي ينفّذ `SELECT set_config('app.org_id', ..., true)`.
   - اختبار الحارس `test_ci_rls_coverage_guard_enforces_force_rls_on_all_tenant_tables` يفشل تلقائياً إذا أُنشئ أي جدول جديد في `public` بدون `ENABLE + FORCE ROW LEVEL SECURITY`.
3. **العزل على مستوى السجل وصلاحيات الويب (`RecordScopePolicy` + PyCasbin Web RBAC):**
   - في `framework/security/record_scope.py`: يرى `tenant_admin` و`manager` كل سجلات الشركة، بينما يرى `member` و`viewer` سجلاتهم المسندة إليهم (`owner_id == ctx.user_id`) أو غير المسندة فقط.
   - جميع مسارات التعديل `POST` في الويب والـ API محمية بـ **Double-Submit CSRF** وفحص **PyCasbin RBAC** (`403 Forbidden` لغير المخوّلين).
4. **حماية الشبكة والدخول (`SSRF Guard` + `LoginRateLimiter`):**
   - `framework/security/ssrf.py` (`safe_fetch()` / `validate_public_url()`): يمنع استهداف عناوين الشبكة الداخلية (`127.0.0.0/8`, `10.0.0.0/8`, `169.254.169.254`) مع إعادة فحص DNS على كل قفزة Redirect.
   - `framework/security/rate_limit.py` (`LoginRateLimiter` + `resolve_client_ip()`): يحدّ محاولات الدخول (`429` + `Retry-After`) مع احترام `TRUSTED_PROXY_IPS` فقط لمنع تزوير ترويسة `X-Forwarded-For`.

---

## 2.5 الإعداد بأسلوب Odoo (`aifw.conf`) وتعدّد `addons_path` (`v1.7.0`)

يدعم `framework/runtime/config.py` ملف إعدادات INI بأسلوب Odoo (`[options]`) مع أولوية واضحة:
`kwargs > Environment Variables > aifw.conf (AIFW_CONFIG / ./aifw.conf) > .env`.
- `db_host = False` ← `127.0.0.1`، `db_port = False` ← `5432`.
- `db_user` / `db_password` مع خيار فصل `db_owner_user` و`db_admin_user` للحفاظ على دور `NOBYPASSRLS` في التشغيل اليومي.
- `addons_path = modules,/path/to/custom_addons`: يكتشف `ModuleLoader` و`discover_migration_locations()` جميع الوحدات وفروع Alembic تلقائياً عبر كل المسارات المفصولة بفاصلة.
- أوامر الـ CLI (`cli/aifw.py`): `aifw -c aifw.conf [-d <db>] db-list | db-create --with-demo | db-drop | db-upgrade | seed-demo | pilot-check | server | shell | bootstrap | new-module`، بالإضافة إلى مدير قواعد البيانات على الويب `/web/database/manager`.
- **أدوات المطور الموحّدة (`framework/runtime/domain.py`, `framework/runtime/crud.py`, `framework/web/routes_auto_crud.py`):**
  - محرك `Domain` آمن بلا `eval` (مثل `["|", ("stage", "=", "qualified"), ("company", "ilike", "رواد")]`) يُترجم مباشرةً إلى SQLAlchemy 2.0.
  - `BaseCRUDService` مع hooks دورة الحياة (`before/after create/write/unlink`)، النسخ (`copy`)، الأرشفة (`ActiveMixin`)، صلاحيات الحقول على السيرفر، و`ctx.sudo(reason=...)` المسجّل تلقائياً في `AuditLog`.
  - `ModelRegistry` يولّد تلقائياً REST API موحّدة (`/api/v1/models/{model}`) وأدوات **Auto-MCP** (`search_<model>`, `create_<model>`) تعمل حصراً بصلاحيات المستخدم المستدعي عبر `/api/v1/ai/mcp/invoke`.
  - طرفية المطور التفاعلية `aifw -c aifw.conf shell` (أو `-e "..."`).

---

## 3. إنشاء وحدة أعمال جديدة في 5 دقائق (`aifw new-module`)

### الخطوة 1: توليد الهيكل تلقائياً
```bash
.venv/bin/aifw new-module sales_deals \
  --title-ar "الصفقات" \
  --title-en "Sales Deals" \
  --path deals
```
يولّد الأمر تلقائياً:
- `modules/sales_deals/module.toml` (البيانات والصلاحيات وAction URL `/app/deals`)
- `modules/sales_deals/models.py` (بنموذج `CoreBase, TenantMixin` وحقول `fields.*`)
- `modules/sales_deals/views.py` (`FormView` + `ListView` + `KanbanView` تصريحية)
- `modules/sales_deals/plugin.py` (تسجيل تلقائي عبر `pluggy` مع دعم `from .views import ...`)
- `modules/sales_deals/migrations/versions/sales_deals_0001_init.py` (فرع Alembic مستقل محمي بـ `FORCE RLS`)
- `modules/sales_deals/locales/{ar,en}/LC_MESSAGES/messages.po`

### الخطوة 2: كتابة الموديلات بأسلوب Odoo فوق SQLAlchemy 2.0 (`framework/runtime/fields.py`)
```python
from sqlalchemy.orm import Mapped
from framework.runtime import fields
from framework.runtime.db import CoreBase, TenantMixin

class Deal(CoreBase, TenantMixin):
    __tablename__ = "mod_sales_deals_deals"

    id: Mapped[UUID] = fields.Id()
    code: Mapped[str] = fields.Char(64, index=True, default="")
    title: Mapped[str] = fields.Char(180, required=True, default=None)
    amount: Mapped[Decimal] = fields.Monetary(default=0)
    stage: Mapped[str] = fields.Selection(("new", "proposal", "won"), default="new")

    # Many2one
    owner_id: Mapped[UUID | None] = fields.Many2one("users", required=False, ondelete="SET NULL")
    owner = fields.Many2oneRel("User", foreign_keys="[Deal.owner_id]")

    # One2many / Many2many (انظر modules/contacts_demo/models.py كمثال مرجعي كامل)
```

### الخطوة 3: العروض التصريحية + الـ Widgets + توسيع العروض بدون XPath
بدلاً من كتابة ملفات HTML أو XML معقدة، عرّف الشاشة في `views.py`:
- **`FormView`**: شريط تحكم علوي، `statusbar`، `header_widgets` (`many2many_tags`)، `stat_buttons`، مجموعات عمودين `FieldGroup`، تبويبات `NotebookTab` (`one2many_table`، `textarea`)، شريط `Unified Chatter`، وزر `pdf_url_template`.
- **`ListView`**: أعمدة تصريحية + `filters` + `group_by_options` + `supports_favorites=True`.
- **`KanbanView`**: لوحة مراحل مجمّعة مع سحب وإفلات (`draggable=True`, `move_url_template`).
- **توسيع شاشة وحدة أخرى من وحدتك (`extend_views` hook):**
  ```python
  @hookimpl
  def extend_views(self, registry: Any) -> None:
      registry.extend(
          "contacts_demo.contact_form",
          lambda v: v.insert_after("email", Field("ai_score", label="تقييم AI", widget="progressbar")),
      )
  ```
- **الـ 15 Widget الجاهزة (`WidgetRegistry`):**
  `char`, `email`, `phone`, `url`, `textarea`, `selection`, `boolean_toggle`, `monetary`, `badge`, `progressbar`, `statusbar`, `many2one`, `many2many_tags`, `one2many_table`, `ai_suggest`.

### الخطوة 4: القوائم الهرمية (`MenuRegistry`)
```python
@hookimpl
def register_menus(self, registry: Any) -> None:
    registry.register(
        MenuItem(
            id="crm.deals",
            label="الصفقات",
            label_en="Deals",
            icon="ti-currency-dollar",
            action_id="sales_deals.deals",
            parent_id="crm",  # مجموعات جاهزة: crm, ai_ops, admin_sec, apps
            sequence=2,
        )
    )
```

---

## 4. محرك الأتمتة، المهام المجدولة، الـ Chatter، والمستندات

| الخدمة | المسار في الكود | الاستخدام الأساسي |
|---|---|---|
| **Event Automation Rules** | `framework/ai/automation.py` (`AutomationEngine`) | يستمع لكل `DomainEvent` على `EventBus("*")` وينفّذ `run_agent` (LangGraph) أو `webhook` أو `post_chatter` أو `emit_event` |
| **Scheduled Jobs / Cron** | `framework/ai/automation.py` (`SchedulerService`) | مهام Interval و5-field Cron محمية بـ `FOR UPDATE SKIP LOCKED` داخل `tenant_transaction` لكل شركة (صفر Redis) |
| **Unified Chatter & Tracking** | `framework/runtime/chatter.py` (`ChatterService`) | `chatter.track_changes(...)` و`chatter.post_message(...)` لتتبع الحقول وملاحظات البشر ووكلاء AI |
| **Smart Sequences** | `framework/runtime/sequences.py` (`SequenceService`) | `await sequences.next_code(org_id, "contacts.contact", default_prefix="CNT/")` ← `CNT/2026/0001` |
| **PDF & Email Generator** | `framework/templates/documents.py` (`DocumentService`) | `await docs.render_pdf("documents/contact_brief.html", ctx)` عبر WeasyPrint RTL + `docs.render_email(...)` |
| **Saved Favorite Searches** | `framework/runtime/saved_filters.py` (`SavedFilterService`) | حفظ الفلاتر والتجميع (`Group By`) per-user أو shared عبر الشركة |

---

## 5. محرك الذكاء الاصطناعي وربط Odoo 19

- **Structured LLM Calls & Observability:** `framework/ai/llm_gateway.py` (`LiteLLMGateway`) مع إعادة محاولة تلقائية والتحقق بـ Pydantic v2 وحساب التكلفة وربط `Langfuse` الاختياري.
- **Restart-Resilient HITL Agents:** `framework/ai/runtime.py` (`DurableAgentRuntime`) باستخدام `LangGraph` + `AsyncPostgresSaver` في Schema معزول `langgraph_state` وبوابات `interrupt()` نقية وواجهة اعتماد مباشرة في `/app/approvals`.
- **Hybrid Semantic RAG + Pre-Retrieval ACL:** `framework/ai/rag.py` (`HybridRAGService`) يدمج تضمينات `LiteLLM/Gemini text-embedding-004` (`normalize_embedding_dim` ← `128`) + `pgvector` HNSW + PostgreSQL Full-Text Search (RRF) مع تصفية الصلاحيات قبل الاسترجاع وfallback محلي حتمي.
- **Custom Background Workers:** `AutomationEngine.register_action_handler()` يتيح للوحدات تسجيل معالجات خلفية فوق `SchedulerService` (`SKIP LOCKED` + `FORCE RLS`) مثل `ai_sales.imap_poll` و`ai_sales.sequence_drip` و`ai_sales.run_campaign` و`ai_sales.odoo_sync`.
- **MCP Server:** `framework/ai/mcp_server.py` (`PlatformMCPServer`) يعرض أدوات `READ_ONLY` و`HITL_WRITE` محكومة.
- **Odoo 19 Connector (وضع AI Sidecar ثنائي الاتجاه):** `modules/odoo_connector/` يدعم API `/json/2` الجديد مع fallback تلقائي لـ XML-RPC وتخزين مفاتيح Odoo مشفرة داخل `MultiFernet` Vault، مع دعم القراءة العكسية (`read_crm_leads`) لمزامنة الحالات من Odoo.

---

## 6. بوابة الجودة قبل أي Commit أو Pull Request

```bash
make check
```
ينفّذ تلقائياً:
1. `ruff check` (الأسلوب + تعقيد `C901 <= 15`)
2. `mypy` (فحص الأنواع الكامل)
3. `lint-imports` (عقود الـ 7 طبقات وعزل الوحدات)
4. `pytest -v` (اختبارات الوحدة + التكامل ضد PostgreSQL 16 `NOBYPASSRLS` + حارس RLS + تقييمات الـ AI)


---

## 9. تطبيق المبيعات الذكية المرجعي وسجل المحوّلات وعمّال الخلفية (`modules/ai_sales` — `v1.7.0`)

تُعدّ وحدة [`modules/ai_sales`](modules/ai_sales/) التطبيق المرجعي الكامل فوق الإطار وتوضح كيف يبني المطور نظام وكلاء ذكاء متكامل معزول بـ `FORCE RLS` وبدون أي Hardcoding:

### أ) إضافة أداة جديدة أو تعطيل أداة موجودة (`AISalesAdapterRegistry`)
- جميع الأدوات مسجّلة في [`modules/ai_sales/adapters.py`](modules/ai_sales/adapters.py) باستخدام `@adapter_registry.register(...)`.
- لإضافة أداة جديدة (مثلاً محرك بحث أو CRM جديد)، أضف Class واحدة مزوّدة بالديكوريتور وحدد `stage`, `category`, `label_key`, `tier`, `secret_field`:
  ```python
  @adapter_registry.register(
      "my_crm",
      stage=8,
      category="crm",
      label_key="ai_sales.provider_my_crm",
      tier="key",
      secret_field="my_crm_token",
  )
  class MyCRMAdapter:
      ...
  ```
- تظهر الأداة تلقائياً في **لوحة تفعيل وتعطيل الأدوات** وفي **خزنة المفاتيح المشفّرة** (`/app/ai-sales-settings`) دون أي تعديل في القوالب.

### ب) أزرار الإجراءات التصريحية في النماذج (`FormView.action_buttons`)
- يدعم `FormView` في [`framework/kernel/views.py`](framework/kernel/views.py) تعريف `ActionButton` (بأسلوب `<header><button>` في Odoo) تُعرض تلقائياً في شريط التحكم العلوي للنماذج مع حماية CSRF وHTMX (مثل أزرار **إرسال إلى Odoo 19**، **تسليم للمندوب**، و**إعادة التقييم AI**).

### ج) سياسة التخزين في قاعدة البيانات فقط (Zero Hardcoding)
- **المفاتيح والأسرار:** تُحفظ وتُقرأ أولاً من `tenant_secrets` عبر `AuthService.put_secret` / `get_secret` (`MultiFernet`).
- **مكتبة مستندات الشركة:** تُخزَّن في `rag_documents` و`rag_chunks` عبر `HybridRAGService` (`pgvector` + SQL `Pre-Retrieval ACL`).
- **إعدادات الشركة والميزات وPDPL:** تُخزَّن في `mod_ai_sales_settings` و`mod_ai_sales_pdpl_registry` (جميعها خاضعة لحارس `FORCE RLS` الآلي في الـ CI).
