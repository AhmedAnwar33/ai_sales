# سجل المهام ببوابات التحقق — Task Ledger (`ai_first_platform`)

| ID | الأولوية | الحالة | المهمة | بوابة القبول | الدليل |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PLAT-001` | P0 | `VERIFIED` | المراحل 0–5: النواة، الأمان، الترجمة، الوحدات، محرك الـ AI، ورابط Odoo 19 | `make check` exit 0 | `v1.0.0` (`02cf147`) |
| `PLAT-002` | P1 | `VERIFIED` | ثيم Tabler RTL + Error Wizard + نموذج المستخدم متعدد الشركات + `fields.py` | `make check` + Chrome Beta | `732e8b3`, `502ea8d`, `61aba2d` |
| `PLAT-003` | P1 | `VERIFIED` | محرك العروض التصريحي (`Form`/`List`/`Kanban`) + 15 Widget + سحب وإفلات Kanban | `make check` + Chrome Beta | `b97aca3`, `b94b138`, `efdbfb3` |
| `PLAT-004` | P1 | `VERIFIED` | حزمة P1: Unified Chatter + Field Tracking + Event Automation + `SKIP LOCKED` Cron | `make check` (35 passed) + Chrome Beta | `c0ea88e` |
| `PLAT-005` | P2 | `VERIFIED` | حزمة P2: Sequences + WeasyPrint PDF/Email + Record Scope + GroupBy/Favorites + `MenuRegistry` | `make check` (37 passed) + Chrome Beta | `09b43bb` |
| `PLAT-006` | P1 | `VERIFIED` | التوثيق الرسمي ثنائي اللغة + خرائط Archify + GitHub CI + `LICENSE`/`CONTRIBUTING`/`SECURITY` | Archify pass + `make check` | `v1.5.0` (`80dcc1a`) |
| `OSS-001` | P2 | `VERIFIED` | توطين HTMX وAlpine.js وSortableJS محلياً (صفر روابط CDN خارجية) | `test_zero_inline_locale_ternaries_and_zero_external_cdns_in_templates` | `v1.5.1` |
| `OSS-002` | P2 | `VERIFIED` | حماية Double-Submit CSRF Middleware لنماذج `/app/*` + حقن تلقائي في HTMX/Forms/DnD | `test_oss_double_submit_csrf_blocks_forged_cookie_post_and_allows_valid_token` | `v1.5.1` |
| `OSS-003` | P2 | `VERIFIED` | ملف `docker-compose.yml` + `infra/postgres/init-roles.sql` لتشغيل PG16 و3 أدوار بأمر واحد | File & compose config verified | `v1.5.1` |
| `OSS-004` | P3 | `VERIFIED` | تفكيك `_handle_user_form_submit` + نقل كل النصوص إلى Babel `.po`/`.mo` (0 نصوص مضمنة) | Archify Code Analysis (`0` errors, `0` warnings) + `make check` | `v1.5.1` |
