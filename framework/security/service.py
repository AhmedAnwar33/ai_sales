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


class AuthService:
    """Pure multi-tenant Auth, Rotating Refresh, Scoped API Keys, Vault & Audit service."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        cfg: Settings | None = None,
        rbac: CasbinRBACService | None = None,
        vault: SecretVault | None = None,
    ) -> None:
        self._sf = session_factory
        self._cfg = cfg or get_settings()
        self.rbac = rbac or CasbinRBACService()
        self.vault = vault or SecretVault(self._cfg)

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

    async def login(self, *, email: str, password: str, org_slug: str | None = None) -> dict[str, Any]:
        norm_email = email.strip().lower()
        async with unscoped_transaction(self._sf) as session:
            user = (await session.execute(select(User).where(User.email == norm_email))).scalar_one_or_none()
            if user is None or not user.is_active or not verify_password(password, user.password_hash):
                raise AppError("auth.invalid_credentials", status_code=401)
            membership = await self._resolve_membership(session, user.id, org_slug)
            user.last_login_at = _utc_now()
            access_token, raw_refresh, _ = await self._issue_token_pair(session, user=user, membership=membership)
            org_id, user_id, role = membership.org_id, user.id, membership.role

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
            perms = await self.rbac.list_permissions_for_role(session, org_id, role)
        return OrgContext(
            user_id=user_id,
            org_id=org_id,
            role=role,
            is_superadmin=is_superadmin,
            permissions=perms,
        )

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
