from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.config import Settings, get_settings
from framework.runtime.db import tenant_transaction, unscoped_transaction
from framework.security.models import (
    ApiKey,
    AuditLog,
    Membership,
    Organization,
    RefreshToken,
    TenantSecret,
    User,
)
from framework.security.passwords import hash_password, verify_password
from framework.security.rate_limit import LoginRateLimiter
from framework.security.rbac import CasbinRBACService
from framework.security.tokens import (
    create_access_token,
    decode_access_token,
    generate_opaque_token,
    hash_opaque_token,
)
from framework.security.vault import SecretVault

REFRESH_TTL_DAYS = 14


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


DEFAULT_UI_PREFS: dict[str, str] = {
    "colorMode": "auto",
    "primaryColor": "blue",
    "themeBase": "slate",
    "radiusMode": "default",
    "fontFamily": "cairo",
    "fontSize": "medium",
    "sidebarMode": "light",
    "navLayout": "navbar",
    "containerWidth": "default",
    "navbarBehavior": "sticky",
    "navStyle": "attached",
    "offcanvasStyle": "attached",
}

ALLOWED_UI_PREF_VALUES: dict[str, frozenset[str]] = {
    "colorMode": frozenset({"light", "dark", "auto"}),
    "primaryColor": frozenset({"blue", "odoo", "emerald", "indigo", "teal", "orange", "rose"}),
    "themeBase": frozenset({"slate", "gray", "zinc", "neutral", "stone"}),
    "radiusMode": frozenset({"sharp", "default", "soft"}),
    "fontFamily": frozenset({"cairo", "system", "mono"}),
    "fontSize": frozenset({"small", "medium", "large"}),
    "sidebarMode": frozenset({"light", "dark"}),
    "navLayout": frozenset({"navbar", "sidebar"}),
    "containerWidth": frozenset({"default", "fluid", "boxed"}),
    "navbarBehavior": frozenset({"default", "sticky"}),
    "navStyle": frozenset({"attached", "floating"}),
    "offcanvasStyle": frozenset({"attached", "floating"}),
}


def sanitize_ui_preferences(raw: dict[str, Any] | None) -> dict[str, str]:
    """Merge stored/incoming UI theme prefs with safe defaults, filtering strictly by allowlist."""
    merged = dict(DEFAULT_UI_PREFS)
    if not isinstance(raw, dict):
        return merged
    for key, allowed in ALLOWED_UI_PREF_VALUES.items():
        val = raw.get(key)
        if isinstance(val, str) and val in allowed:
            merged[key] = val
    return merged


class AuthService:
    """Pure multi-tenant Auth, Rotating Refresh, Scoped API Keys, Vault & Audit service."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        cfg: Settings | None = None,
        rbac: CasbinRBACService | None = None,
        vault: SecretVault | None = None,
        rate_limiter: LoginRateLimiter | None = None,
    ) -> None:
        self._sf = session_factory
        self._cfg = cfg or get_settings()
        self.rbac = rbac or CasbinRBACService()
        self.vault = vault or SecretVault(self._cfg)
        self.rate_limiter = rate_limiter or LoginRateLimiter(
            max_attempts=self._cfg.auth_login_max_attempts,
            lockout_seconds=self._cfg.auth_login_lockout_seconds,
            ip_max_attempts=self._cfg.auth_login_ip_max_attempts,
            session_factory=session_factory,
        )

    async def record_audit(
        self,
        session: AsyncSession,
        *,
        org_id: UUID,
        actor_user_id: UUID | None,
        action: str,
        resource: str,
        resource_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        session.add(
            AuditLog(
                org_id=org_id,
                actor_user_id=actor_user_id,
                action=action,
                resource=resource,
                resource_id=resource_id,
                metadata_json=metadata or {},
            )
        )

    async def bootstrap_organization(
        self,
        *,
        org_slug: str,
        org_name: str,
        admin_email: str,
        admin_name: str,
        admin_password: str,
        default_locale: str = "ar",
    ) -> dict[str, Any]:
        slug = org_slug.strip().lower()
        email = admin_email.strip().lower()

        async with unscoped_transaction(self._sf) as session:
            dup_org = (await session.execute(select(Organization.id).where(Organization.slug == slug))).scalar_one_or_none()
            if dup_org is not None:
                raise AppError("org.slug_exists", status_code=409, params={"slug": slug})
            dup_user = (await session.execute(select(User.id).where(User.email == email))).scalar_one_or_none()
            if dup_user is not None:
                raise AppError("auth.email_exists", status_code=409, params={"email": email})

            org = Organization(slug=slug, name=org_name.strip(), default_locale=default_locale)
            user = User(email=email, full_name=admin_name.strip(), password_hash=hash_password(admin_password), locale=default_locale)
            session.add_all([org, user])
            await session.flush()
            session.add(Membership(user_id=user.id, org_id=org.id, role="tenant_admin"))
            org_id, user_id = org.id, user.id

        async with tenant_transaction(org_id, self._sf) as session:
            await self.rbac.seed_default_permissions(session, org_id)
            await self.record_audit(
                session,
                org_id=org_id,
                actor_user_id=user_id,
                action="org.bootstrapped",
                resource="organization",
                resource_id=str(org_id),
                metadata={"slug": slug},
            )

        return {"org_id": str(org_id), "org_slug": slug, "user_id": str(user_id), "email": email, "role": "tenant_admin"}

    async def _issue_token_pair(
        self,
        session: AsyncSession,
        *,
        user: User,
        membership: Membership,
        family_id: UUID | None = None,
    ) -> tuple[str, str, RefreshToken]:
        access_token = create_access_token(
            user_id=user.id,
            org_id=membership.org_id,
            role=membership.role,
            is_superadmin=user.is_superadmin,
            cfg=self._cfg,
        )
        raw_refresh = generate_opaque_token(prefix="rft_")
        rt = RefreshToken(
            user_id=user.id,
            org_id=membership.org_id,
            token_hash=hash_opaque_token(raw_refresh),
            family_id=family_id or uuid4(),
            expires_at=_utc_now() + timedelta(days=REFRESH_TTL_DAYS),
        )
        session.add(rt)
        await session.flush()
        return access_token, raw_refresh, rt

    async def _resolve_membership(self, session: AsyncSession, user_id: UUID, org_slug: str | None) -> Membership:
        stmt = (
            select(Membership)
            .join(Organization, Organization.id == Membership.org_id)
            .where(Membership.user_id == user_id, Membership.is_active.is_(True), Organization.is_active.is_(True))
        )
        if org_slug:
            stmt = stmt.where(Organization.slug == org_slug.strip().lower())
        membership = (await session.execute(stmt.limit(1))).scalar_one_or_none()
        if membership is None:
            raise AppError("auth.no_active_membership", status_code=403)
        return membership

    async def login(
        self,
        *,
        email: str,
        password: str,
        org_slug: str | None = None,
        client_ip: str = "unknown",
    ) -> dict[str, Any]:
        norm_email = email.strip().lower()
        await self.rate_limiter.check_allowed_async(email=norm_email, client_ip=client_ip)
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.email == norm_email))).scalar_one_or_none()
            if user is None or not user.is_active or not verify_password(password, user.password_hash):
                await self.rate_limiter.record_failure_async(email=norm_email, client_ip=client_ip)
                raise AppError("auth.invalid_credentials", status_code=401)
            membership = await self._resolve_membership(session, user.id, org_slug)
            user.last_login_at = _utc_now()
            access_token, raw_refresh, _ = await self._issue_token_pair(session, user=user, membership=membership)
            org_id, user_id, role = membership.org_id, user.id, membership.role

        await self.rate_limiter.record_success_async(email=norm_email, client_ip=client_ip)
        async with tenant_transaction(org_id, self._sf) as session:
            await self.record_audit(
                session, org_id=org_id, actor_user_id=user_id, action="auth.login", resource="user", resource_id=str(user_id)
            )

        return {
            "access_token": access_token,
            "refresh_token": raw_refresh,
            "token_type": "bearer",
            "user_id": str(user_id),
            "org_id": str(org_id),
            "role": role,
        }

    async def refresh_session(self, raw_refresh_token: str) -> dict[str, Any]:
        if not raw_refresh_token:
            raise AppError("auth.missing_refresh_token", status_code=401)
        token_hash = hash_opaque_token(raw_refresh_token)
        now = _utc_now()
        rejection_code: str | None = None
        result: dict[str, Any] | None = None

        async with unscoped_transaction(self._sf) as session:
            rt = (
                await session.execute(select(RefreshToken).where(RefreshToken.token_hash == token_hash))
            ).scalar_one_or_none()
            if rt is None:
                rejection_code = "auth.invalid_refresh_token"
            elif rt.revoked_at is not None:
                # Replay/reuse detected -> revoke entire token family and COMMIT before raising!
                await session.execute(
                    update(RefreshToken)
                    .where(RefreshToken.family_id == rt.family_id, RefreshToken.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
                rejection_code = "auth.refresh_token_reused"
            elif rt.expires_at <= now:
                rt.revoked_at = now
                rejection_code = "auth.refresh_token_expired"
            else:
                user = (await session.execute(select(User).where(User.id == rt.user_id))).scalar_one_or_none()
                membership = (
                    await session.execute(
                        select(Membership).where(
                            Membership.user_id == rt.user_id,
                            Membership.org_id == rt.org_id,
                            Membership.is_active.is_(True),
                        )
                    )
                ).scalar_one_or_none()
                if user is None or not user.is_active or membership is None:
                    rt.revoked_at = now
                    rejection_code = "auth.invalid_refresh_token"
                else:
                    access_token, new_raw_refresh, new_rt = await self._issue_token_pair(
                        session, user=user, membership=membership, family_id=rt.family_id
                    )
                    rt.revoked_at = now
                    rt.replaced_by_id = new_rt.id
                    result = {
                        "access_token": access_token,
                        "refresh_token": new_raw_refresh,
                        "token_type": "bearer",
                        "user_id": str(user.id),
                        "org_id": str(membership.org_id),
                        "role": membership.role,
                    }

        if rejection_code is not None or result is None:
            raise AppError(rejection_code or "auth.invalid_refresh_token", status_code=401)
        return result

    async def logout(self, raw_refresh_token: str | None) -> None:
        if not raw_refresh_token:
            return
        token_hash = hash_opaque_token(raw_refresh_token)
        async with unscoped_transaction(self._sf) as session:
            await session.execute(
                update(RefreshToken)
                .where(RefreshToken.token_hash == token_hash, RefreshToken.revoked_at.is_(None))
                .values(revoked_at=_utc_now())
            )

    async def resolve_bearer_context(self, token: str) -> OrgContext:
        claims = decode_access_token(token, cfg=self._cfg)
        user_id = UUID(str(claims["sub"]))
        org_id = UUID(str(claims["org_id"]))
        role = str(claims.get("role") or "viewer")
        is_superadmin = bool(claims.get("is_superadmin", False))
        async with tenant_transaction(org_id, self._sf) as session:
            perms, _ = await self.rbac.list_effective_permissions(
                session, org_id=org_id, role=role, user_id=user_id
            )
        return OrgContext(
            user_id=user_id,
            org_id=org_id,
            role=role,
            is_superadmin=is_superadmin,
            permissions=perms,
        )

    async def list_user_organizations(self, user_id: UUID) -> list[dict[str, Any]]:
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
            default_org_id = user.default_org_id if user else None
            rows = (
                await session.execute(
                    select(Organization.id, Organization.slug, Organization.name, Membership.role)
                    .join(Membership, Membership.org_id == Organization.id)
                    .where(
                        Membership.user_id == user_id,
                        Membership.is_active.is_(True),
                        Organization.is_active.is_(True),
                    )
                    .order_by(Organization.name.asc())
                )
            ).all()
        return [
            {
                "org_id": str(r[0]),
                "slug": r[1],
                "name": r[2],
                "role": r[3],
                "is_default": default_org_id == r[0],
            }
            for r in rows
        ]

    async def switch_organization(self, *, user_id: UUID, target_org_id: UUID) -> dict[str, Any]:
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
            if user is None or not user.is_active:
                raise AppError("auth.invalid_credentials", status_code=401)
            membership = (
                await session.execute(
                    select(Membership)
                    .join(Organization, Organization.id == Membership.org_id)
                    .where(
                        Membership.user_id == user_id,
                        Membership.org_id == target_org_id,
                        Membership.is_active.is_(True),
                        Organization.is_active.is_(True),
                    )
                )
            ).scalar_one_or_none()
            if membership is None:
                raise AppError("auth.no_active_membership", status_code=403)
            access_token = create_access_token(
                user_id=user.id,
                org_id=membership.org_id,
                role=membership.role,
                is_superadmin=user.is_superadmin,
                cfg=self._cfg,
            )
            role = membership.role

        async with tenant_transaction(target_org_id, self._sf) as session:
            await self.record_audit(
                session,
                org_id=target_org_id,
                actor_user_id=user_id,
                action="auth.org_switched",
                resource="organization",
                resource_id=str(target_org_id),
            )
        return {"access_token": access_token, "org_id": str(target_org_id), "role": role}

    async def _manageable_orgs(self, session: AsyncSession, actor: OrgContext) -> list[Organization]:
        stmt = select(Organization).where(Organization.is_active.is_(True)).order_by(Organization.name.asc())
        if not actor.is_superadmin:
            stmt = (
                stmt.join(Membership, Membership.org_id == Organization.id)
                .where(
                    Membership.user_id == actor.user_id,
                    Membership.is_active.is_(True),
                    Membership.role == "tenant_admin",
                )
            )
        return list((await session.execute(stmt)).scalars().all())

    async def get_user_access_profile(
        self,
        *,
        actor: OrgContext,
        target_user_id: UUID | None,
    ) -> dict[str, Any]:
        """Load Odoo-style User form data: profile + allowed organizations + per-module PyCasbin permissions."""
        async with unscoped_transaction(self._sf) as session:
            orgs = await self._manageable_orgs(session, actor)
            if not any(o.id == actor.org_id for o in orgs):
                cur_org = (
                    await session.execute(select(Organization).where(Organization.id == actor.org_id))
                ).scalar_one_or_none()
                if cur_org is not None:
                    orgs.insert(0, cur_org)

            user_data: dict[str, Any] = {
                "user_id": "",
                "email": "",
                "full_name": "",
                "phone": "",
                "locale": "ar",
                "timezone": "Africa/Cairo",
                "default_org_id": str(actor.org_id),
                "is_active": True,
                "is_superadmin": False,
            }
            memberships_by_org: dict[str, dict[str, Any]] = {}
            active_role = "member"

            if target_user_id is not None:
                user = (await session.execute(select(User).where(User.id == target_user_id))).scalar_one_or_none()
                if user is None:
                    raise AppError("users.not_found", status_code=404, params={"user_id": str(target_user_id)})
                user_data = {
                    "user_id": str(user.id),
                    "email": user.email,
                    "full_name": user.full_name,
                    "phone": user.phone,
                    "locale": user.locale,
                    "timezone": user.timezone,
                    "default_org_id": str(user.default_org_id or actor.org_id),
                    "is_active": user.is_active,
                    "is_superadmin": user.is_superadmin,
                }
                m_rows = (
                    await session.execute(select(Membership).where(Membership.user_id == user.id))
                ).scalars().all()
                for m in m_rows:
                    memberships_by_org[str(m.org_id)] = {
                        "role": m.role,
                        "job_title": m.job_title,
                        "department": m.department,
                        "is_active": m.is_active,
                    }
                    if m.org_id == actor.org_id:
                        active_role = m.role

        async with tenant_transaction(actor.org_id, self._sf) as session:
            eff_perms, is_custom = await self.rbac.list_effective_permissions(
                session,
                org_id=actor.org_id,
                role=active_role,
                user_id=target_user_id,
            )

        return {
            "user": user_data,
            "manageable_orgs": [
                {"org_id": str(o.id), "slug": o.slug, "name": o.name, "currency": o.currency}
                for o in orgs
            ],
            "memberships_by_org": memberships_by_org,
            "effective_permissions": sorted(eff_perms),
            "is_custom_permissions": is_custom,
        }

    async def save_user_access_profile(
        self,
        *,
        actor: OrgContext,
        target_user_id: UUID | None,
        email: str,
        full_name: str,
        phone: str = "",
        locale: str = "ar",
        timezone_name: str = "Africa/Cairo",
        password: str = "",
        is_active: bool = True,
        default_org_id: UUID | None = None,
        org_assignments: list[dict[str, Any]] | None = None,
        module_permissions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Atomically save User profile, multi-company Memberships, and per-user PyCasbin module permissions."""
        norm_email = email.strip().lower()
        clean_name = full_name.strip()
        assignments = org_assignments or [{"org_id": actor.org_id, "role": "member", "job_title": "", "department": ""}]

        async with unscoped_transaction(self._sf) as session:
            allowed_org_ids = {o.id for o in await self._manageable_orgs(session, actor)} | {actor.org_id}
            user = await self._upsert_user_record(
                session,
                target_user_id=target_user_id,
                email=norm_email,
                full_name=clean_name,
                phone=phone.strip(),
                locale=locale.strip() or "ar",
                timezone_name=timezone_name.strip() or "Africa/Cairo",
                password=password,
                is_active=is_active,
                default_org_id=default_org_id or actor.org_id,
            )
            await self._sync_user_memberships(
                session,
                actor=actor,
                user_id=user.id,
                allowed_org_ids=allowed_org_ids,
                assignments=assignments,
            )
            uid = user.id

        saved_perms: list[str] = []
        async with tenant_transaction(actor.org_id, self._sf) as session:
            if module_permissions is not None:
                saved_perms = await self.rbac.set_user_permissions(
                    session, org_id=actor.org_id, user_id=uid, permissions=module_permissions
                )
            await self.record_audit(
                session,
                org_id=actor.org_id,
                actor_user_id=actor.user_id,
                action="users.access_updated" if target_user_id else "users.created",
                resource="user",
                resource_id=str(uid),
                metadata={"email": norm_email, "orgs_count": len(assignments), "perms_count": len(saved_perms)},
            )
        return {"user_id": str(uid), "email": norm_email, "full_name": clean_name, "permissions": saved_perms}

    async def _upsert_user_record(
        self,
        session: AsyncSession,
        *,
        target_user_id: UUID | None,
        email: str,
        full_name: str,
        phone: str,
        locale: str,
        timezone_name: str,
        password: str,
        is_active: bool,
        default_org_id: UUID,
    ) -> User:
        if target_user_id is None:
            dup = (await session.execute(select(User.id).where(User.email == email))).scalar_one_or_none()
            if dup is not None:
                raise AppError("auth.email_exists", status_code=409, params={"email": email})
            user = User(
                email=email,
                full_name=full_name,
                password_hash=hash_password(password),
                phone=phone,
                locale=locale,
                timezone=timezone_name,
                default_org_id=default_org_id,
                is_active=is_active,
            )
            session.add(user)
            await session.flush()
            return user

        existing_user = (
            await session.execute(select(User).where(User.id == target_user_id))
        ).scalar_one_or_none()
        if existing_user is None:
            raise AppError("users.not_found", status_code=404)
        existing_user.email = email
        existing_user.full_name = full_name
        existing_user.phone = phone
        existing_user.locale = locale
        existing_user.timezone = timezone_name
        existing_user.is_active = is_active
        existing_user.default_org_id = default_org_id
        if password.strip():
            existing_user.password_hash = hash_password(password.strip())
        await session.flush()
        return existing_user

    async def _sync_user_memberships(
        self,
        session: AsyncSession,
        *,
        actor: OrgContext,
        user_id: UUID,
        allowed_org_ids: set[UUID],
        assignments: list[dict[str, Any]],
    ) -> None:
        existing_rows = (
            await session.execute(
                select(Membership).where(Membership.user_id == user_id, Membership.org_id.in_(allowed_org_ids))
            )
        ).scalars().all()
        existing_map = {m.org_id: m for m in existing_rows}
        selected_org_ids: set[UUID] = set()

        for item in assignments:
            oid = UUID(str(item["org_id"]))
            if oid not in allowed_org_ids:
                continue
            selected_org_ids.add(oid)
            role = str(item.get("role") or "member")
            job_title = str(item.get("job_title") or "").strip()
            department = str(item.get("department") or "").strip()
            if oid in existing_map:
                m = existing_map[oid]
                m.role = role
                m.job_title = job_title
                m.department = department
                m.is_active = True
            else:
                session.add(
                    Membership(
                        user_id=user_id,
                        org_id=oid,
                        role=role,
                        job_title=job_title,
                        department=department,
                        invited_by_user_id=actor.user_id,
                        is_active=True,
                    )
                )

        for oid, m in existing_map.items():
            if oid not in selected_org_ids:
                m.is_active = False

    async def create_user_in_org(
        self,
        *,
        actor: OrgContext,
        email: str,
        full_name: str,
        password: str,
        role: str = "member",
    ) -> dict[str, Any]:
        norm_email = email.strip().lower()
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.email == norm_email))).scalar_one_or_none()
            if user is None:
                user = User(email=norm_email, full_name=full_name.strip(), password_hash=hash_password(password))
                session.add(user)
                await session.flush()
            existing_m = (
                await session.execute(
                    select(Membership.id).where(Membership.user_id == user.id, Membership.org_id == actor.org_id)
                )
            ).scalar_one_or_none()
            if existing_m is not None:
                raise AppError("org.member_exists", status_code=409, params={"email": norm_email})
            session.add(Membership(user_id=user.id, org_id=actor.org_id, role=role))
            uid = user.id

        async with tenant_transaction(actor.org_id, self._sf) as session:
            await self.record_audit(
                session,
                org_id=actor.org_id,
                actor_user_id=actor.user_id,
                action="users.created",
                resource="user",
                resource_id=str(uid),
                metadata={"email": norm_email, "role": role},
            )
        return {"user_id": str(uid), "email": norm_email, "full_name": full_name.strip(), "role": role}

    async def list_org_users(self, org_id: UUID) -> list[dict[str, Any]]:
        async with unscoped_transaction(self._sf) as session:
            rows = (
                await session.execute(
                    select(User.id, User.email, User.full_name, Membership.role, Membership.is_active)
                    .join(Membership, Membership.user_id == User.id)
                    .where(Membership.org_id == org_id)
                    .order_by(User.created_at.asc())
                )
            ).all()
        return [
            {"user_id": str(r[0]), "email": r[1], "full_name": r[2], "role": r[3], "is_active": bool(r[4])}
            for r in rows
        ]

    async def create_api_key(
        self,
        *,
        actor: OrgContext,
        name: str,
        scopes: list[str],
        expires_days: int | None = None,
    ) -> dict[str, Any]:
        # Embed non-secret org_id hex prefix so API key auth runs strictly inside FORCE RLS!
        prefix = f"sk_live_{actor.org_id.hex}_"
        raw_key = generate_opaque_token(prefix=prefix)
        exp = _utc_now() + timedelta(days=expires_days) if expires_days else None
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = ApiKey(
                org_id=actor.org_id,
                created_by_user_id=actor.user_id,
                name=name.strip(),
                key_prefix=raw_key[:20],
                key_hash=hash_opaque_token(raw_key),
                scopes_json=sorted(set(scopes)),
                expires_at=exp,
            )
            session.add(rec)
            await session.flush()
            key_id = rec.id
            await self.record_audit(
                session,
                org_id=actor.org_id,
                actor_user_id=actor.user_id,
                action="api_keys.created",
                resource="api_key",
                resource_id=str(key_id),
                metadata={"name": name.strip(), "scopes": rec.scopes_json},
            )
        return {"id": str(key_id), "name": name.strip(), "api_key": raw_key, "scopes": sorted(set(scopes))}

    async def list_api_keys(self, org_id: UUID) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (await session.execute(select(ApiKey).order_by(ApiKey.created_at.desc()))).scalars().all()
        return [
            {
                "id": str(k.id),
                "name": k.name,
                "key_prefix": k.key_prefix,
                "scopes": list(k.scopes_json or []),
                "is_revoked": k.revoked_at is not None,
                "revoked_at": k.revoked_at.isoformat() if k.revoked_at else "",
                "expires_at": k.expires_at.isoformat() if k.expires_at else "",
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else "",
                "created_at": k.created_at.isoformat() if k.created_at else "",
            }
            for k in rows
        ]

    async def revoke_api_key(self, *, actor: OrgContext, key_id: UUID) -> dict[str, Any]:
        now = _utc_now()
        async with tenant_transaction(actor.org_id, self._sf) as session:
            rec = (await session.execute(select(ApiKey).where(ApiKey.id == key_id))).scalar_one_or_none()
            if rec is None:
                raise AppError("api_keys.not_found", status_code=404)
            rec.revoked_at = now
            await self.record_audit(
                session,
                org_id=actor.org_id,
                actor_user_id=actor.user_id,
                action="api_keys.revoked",
                resource="api_key",
                resource_id=str(rec.id),
                metadata={"name": rec.name},
            )
            await session.flush()
            return {"id": str(rec.id), "name": rec.name, "revoked_at": now.isoformat()}

    async def authenticate_api_key(self, raw_key: str) -> OrgContext:
        parts = raw_key.split("_", 3)
        if len(parts) < 4 or parts[0] != "sk" or parts[1] != "live":
            raise AppError("auth.invalid_api_key", status_code=401)
        try:
            org_id = UUID(hex=parts[2])
        except ValueError as exc:
            raise AppError("auth.invalid_api_key", status_code=401) from exc

        key_hash = hash_opaque_token(raw_key)
        now = _utc_now()
        async with tenant_transaction(org_id, self._sf) as session:
            rec = (await session.execute(select(ApiKey).where(ApiKey.key_hash == key_hash))).scalar_one_or_none()
            if rec is None or rec.revoked_at is not None or (rec.expires_at and rec.expires_at <= now):
                raise AppError("auth.invalid_api_key", status_code=401)
            rec.last_used_at = now
            actor_uid = rec.created_by_user_id or rec.id
            scopes = frozenset(rec.scopes_json or [])
        return OrgContext(
            user_id=actor_uid,
            org_id=org_id,
            role="api_key",
            is_superadmin=False,
            permissions=scopes,
        )

    async def put_secret(
        self,
        *,
        actor: OrgContext,
        namespace: str,
        secret_key: str,
        value: dict[str, Any],
    ) -> dict[str, Any]:
        ct = self.vault.encrypt_dict(value)
        async with tenant_transaction(actor.org_id, self._sf) as session:
            existing = (
                await session.execute(
                    select(TenantSecret).where(
                        TenantSecret.namespace == namespace,
                        TenantSecret.secret_key == secret_key,
                    )
                )
            ).scalar_one_or_none()
            if existing is None:
                session.add(
                    TenantSecret(
                        org_id=actor.org_id,
                        namespace=namespace,
                        secret_key=secret_key,
                        ciphertext=ct,
                    )
                )
            else:
                existing.ciphertext = ct
            await self.record_audit(
                session,
                org_id=actor.org_id,
                actor_user_id=actor.user_id,
                action="secrets.updated",
                resource="tenant_secret",
                resource_id=f"{namespace}:{secret_key}",
            )
        return {"namespace": namespace, "secret_key": secret_key, "status": "stored"}

    async def get_secret(self, *, org_id: UUID, namespace: str, secret_key: str) -> dict[str, Any]:
        async with tenant_transaction(org_id, self._sf) as session:
            row = (
                await session.execute(
                    select(TenantSecret).where(
                        TenantSecret.namespace == namespace,
                        TenantSecret.secret_key == secret_key,
                    )
                )
            ).scalar_one_or_none()
            if row is None:
                raise AppError("secrets.not_found", status_code=404, params={"namespace": namespace, "key": secret_key})
            return self.vault.decrypt_dict(row.ciphertext)

    async def list_audit_logs(self, org_id: UUID, limit: int = 50) -> list[dict[str, Any]]:
        async with tenant_transaction(org_id, self._sf) as session:
            rows = (
                await session.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(limit))
            ).scalars().all()
        return [
            {
                "id": str(r.id),
                "action": r.action,
                "resource": r.resource,
                "resource_id": r.resource_id,
                "actor_user_id": str(r.actor_user_id) if r.actor_user_id else None,
                "metadata": r.metadata_json,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]

    async def get_user_ui_preferences(self, user_id: UUID) -> dict[str, str]:
        async with unscoped_transaction(self._sf) as session:
            stored = (
                await session.execute(select(User.ui_preferences_json).where(User.id == user_id))
            ).scalar_one_or_none()
        return sanitize_ui_preferences(stored)

    async def update_user_ui_preferences(self, user_id: UUID, prefs: dict[str, Any]) -> dict[str, str]:
        sanitized = sanitize_ui_preferences(prefs)
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
            if user is None:
                raise AppError("auth.user_not_found", status_code=404)
            user.ui_preferences_json = sanitized
        return sanitized
