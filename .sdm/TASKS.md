# Task Ledger — `ai_first_platform`

| ID | Priority | Status | Task | Acceptance Gate | Evidence |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `PLAT-001` | P0 | `VERIFIED` | Phases 0–5 Core, Auth, i18n, Modules, AI Engine & Odoo 19 Connector | `make check` exit 0 | `v1.0.0` (`02cf147`) |
| `PLAT-002` | P1 | `VERIFIED` | Tabler RTL Theme Customizer + Error Wizard + Multi-Company User Form + `fields.py` | `make check` + Chrome Beta | `732e8b3`, `502ea8d`, `61aba2d` |
| `PLAT-003` | P1 | `VERIFIED` | Odoo 18+ Form Sheet + `Many2one` / `One2many` / `Many2many` + `Declarative View Engine` + 15 Widgets + DnD Kanban | `make check` (33 passed) + Chrome Beta | `b97aca3`, `b94b138`, `efdbfb3` |
| `PLAT-004` | P1 | `VERIFIED` | P1 Suite: Unified Chatter + Field Tracking + Event Automation Rules (LangGraph/Webhook) + `SKIP LOCKED` Cron Scheduler | `make check` (35 passed) + Chrome Beta | `c0ea88e` |
| `PLAT-005` | P2 | `VERIFIED` | P2 Suite: Smart Sequences + WeasyPrint RTL PDF/Email + Record Scope + Search GroupBy/Favorites + Hierarchical `MenuRegistry` | `make check` (37 passed) + Chrome Beta | `09b43bb` |
| `PLAT-006` | P1 | `VERIFIED` | v1.5.0 Release Docs, Archify Refresh, GitHub CI, `DEVELOPER_GUIDE.md`, `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md` | Archify pass + `make check` (37 passed) | Current release commit |
| `OSS-001` | P2 | `BACKLOG` | Vendor HTMX, Alpine.js, SortableJS & Cairo font locally for Offline/Strict-CSP support | Zero external CDN links in `base.html` | Pre-public-OSS item |
| `OSS-002` | P2 | `BACKLOG` | Add Double-Submit CSRF protection middleware on `/app/*` HTML form POST routes | Integration test rejecting forged POST | Pre-public-OSS item |
| `OSS-003` | P2 | `BACKLOG` | Add one-command `docker-compose.yml` for local PG16+pgvector + 3-role auto-bootstrap | `docker compose up` -> `/health` 200 | Pre-public-OSS item |
| `OSS-004` | P3 | `BACKLOG` | Split `_handle_user_form_submit` (`routes_users_web.py:153`) to reduce cyclomatic complexity | Archify Code Analysis 0 warnings | Flagged by Archify v1.5 |
