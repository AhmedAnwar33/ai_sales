# ADR-003: Odoo 18+ Clean Path-Based URLs with Dual-Mode SSR/HTMX Routing

- **Status:** Accepted
- **Date:** 2026-12-29

## Context
Hash-based routing (`/#contacts`) breaks deep linking, server hydration, SEO/sharing, and natural browser navigation. Pure client-side SPAs add heavy JS build pipelines.

## Decision
Implement Odoo 18+ clean path-based URLs under `/app/*` using FastAPI + Jinja2 + HTMX + HTML5 History API:
1. Canonical paths: `/app/<slug>` (list/kanban), `/app/<slug>/new` (create), `/app/<slug>/<record_id>` (detail/form), with transient view/search/pagination state in query parameters (`?view=kanban&page=2`).
2. Declarative `path` in `module.toml` `[[actions]]` with automatic fallback `action-<id>` and boot-time uniqueness validation in `ActionRegistry`.
3. Dual-mode rendering: full `base_shell.html` SSR on direct navigation / `F5` reload; `#app-main` partial + OOB title/breadcrumbs + `HX-Push-Url` on `HX-Request: true` and `popstate`.
4. Mandatory `Vary: HX-Request, Accept-Language` response header on all `/app/*` routes, relative `?next=` preservation on login redirect, and catch-all `/app/*` in-shell 404 fallback (while `/api/v1/*` returns strict JSON 404).
