from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest
from sqlalchemy import update

from framework.kernel.context import OrgContext
from framework.kernel.errors import AppError
from framework.runtime.config import Settings
from framework.runtime.db import (
    make_async_engine,
    make_session_factory,
    tenant_transaction,
    unscoped_transaction,
)
from framework.security.models import ApiKey, RefreshToken, User
from framework.security.service import AuthService, sanitize_ui_preferences
from framework.security.tokens import hash_opaque_token


def _make_cfg(migrated_test_db: str) -> Settings:
    return Settings(
        app_env="test",
        database_url=migrated_test_db,
        jwt_secret="sec-svc-comprehensive-test-secret-0123456789",
        _env_file=None,  # type: ignore[call-arg]
    )


@pytest.mark.unit
def test_sanitize_ui_preferences_handles_non_dict_and_invalid_values() -> None:
    defaults = sanitize_ui_preferences(None)
    assert defaults["navLayout"] == "navbar"
    assert defaults["fontSize"] == "medium"

    cleaned = sanitize_ui_preferences(
        {"navLayout": "sidebar", "fontSize": "huge_invalid", "colorMode": 123, "unknownKey": "x"}
    )
    assert cleaned["navLayout"] == "sidebar"
    assert cleaned["fontSize"] == "medium"
    assert cleaned["colorMode"] == "auto"
    assert "unknownKey" not in cleaned


@pytest.mark.integration
async def test_auth_service_bootstrap_login_refresh_logout_and_errors(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    svc = AuthService(sf, cfg=cfg)
    tag = uuid4().hex[:6]
    slug = f"sec-auth-{tag}"
    email = f"owner-{tag}@sec.local"

    try:
        boot = await svc.bootstrap_organization(
            org_slug=slug,
            org_name="Sec Corp",
            admin_email=email,
            admin_name="Sec Owner",
            admin_password="Password#1234",
        )
        user_id = UUID(boot["user_id"])

        # Duplicate org slug & duplicate email -> 409
        with pytest.raises(AppError) as dup_org:
            await svc.bootstrap_organization(
                org_slug=slug,
                org_name="Dup",
                admin_email=f"other-{tag}@sec.local",
                admin_name="Dup",
                admin_password="Password#1234",
            )
        assert dup_org.value.code == "org.slug_exists"

        with pytest.raises(AppError) as dup_email:
            await svc.bootstrap_organization(
                org_slug=f"sec-other-{tag}",
                org_name="Dup Email",
                admin_email=email,
                admin_name="Dup",
                admin_password="Password#1234",
            )
        assert dup_email.value.code == "auth.email_exists"

        # Wrong password -> 401; wrong org slug -> 403
        with pytest.raises(AppError) as bad_pw:
            await svc.login(email=email, password="WrongPassword!", org_slug=slug)
        assert bad_pw.value.code == "auth.invalid_credentials"

        with pytest.raises(AppError) as bad_org:
            await svc.login(email=email, password="Password#1234", org_slug="nonexistent-org")
        assert bad_org.value.code == "auth.no_active_membership"

        # Valid login -> logout(None) is safe -> logout revokes token
        tokens = await svc.login(email=email, password="Password#1234", org_slug=slug)
        await svc.logout(None)
        await svc.logout(tokens["refresh_token"])

        with pytest.raises(AppError) as missing_rt:
            await svc.refresh_session("")
        assert missing_rt.value.code == "auth.missing_refresh_token"

        with pytest.raises(AppError) as unknown_rt:
            await svc.refresh_session("rft_nonexistent_token")
        assert unknown_rt.value.code == "auth.invalid_refresh_token"

        # Expired refresh token -> auth.refresh_token_expired
        tokens2 = await svc.login(email=email, password="Password#1234", org_slug=slug)
        rt2_hash = hash_opaque_token(tokens2["refresh_token"])
        async with unscoped_transaction(sf) as session:
            await session.execute(
                update(RefreshToken)
                .where(RefreshToken.token_hash == rt2_hash)
                .values(expires_at=datetime.now(timezone.utc) - timedelta(minutes=5))
            )
        with pytest.raises(AppError) as expired_rt:
            await svc.refresh_session(tokens2["refresh_token"])
        assert expired_rt.value.code == "auth.refresh_token_expired"

        # Deactivated user cannot refresh or switch org
        tokens3 = await svc.login(email=email, password="Password#1234", org_slug=slug)
        async with unscoped_transaction(sf) as session:
            await session.execute(update(User).where(User.id == user_id).values(is_active=False))
        with pytest.raises(AppError) as inactive_rt:
            await svc.refresh_session(tokens3["refresh_token"])
        assert inactive_rt.value.code == "auth.invalid_refresh_token"

        with pytest.raises(AppError) as inactive_sw:
            await svc.switch_organization(user_id=user_id, target_org_id=UUID(boot["org_id"]))
        assert inactive_sw.value.code == "auth.invalid_credentials"
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_auth_service_user_access_profiles_memberships_and_orgs(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    svc = AuthService(sf, cfg=cfg)
    tag = uuid4().hex[:6]

    try:
        org1 = await svc.bootstrap_organization(
            org_slug=f"prof-a-{tag}",
            org_name="Prof Org A",
            admin_email=f"boss-a-{tag}@sec.local",
            admin_name="Boss A",
            admin_password="Password#1234",
        )
        org2 = await svc.bootstrap_organization(
            org_slug=f"prof-b-{tag}",
            org_name="Prof Org B",
            admin_email=f"boss-b-{tag}@sec.local",
            admin_name="Boss B",
            admin_password="Password#1234",
        )
        org1_id = UUID(org1["org_id"])
        org2_id = UUID(org2["org_id"])
        actor_a = OrgContext(user_id=UUID(org1["user_id"]), org_id=org1_id, role="tenant_admin", is_superadmin=False)
        actor_super = OrgContext(user_id=UUID(org1["user_id"]), org_id=org1_id, role="tenant_admin", is_superadmin=True)

        # list_user_organizations + unauthorized switch_organization
        orgs_for_a = await svc.list_user_organizations(actor_a.user_id)
        assert len(orgs_for_a) == 1 and orgs_for_a[0]["org_id"] == str(org1_id)

        with pytest.raises(AppError) as sw_denied:
            await svc.switch_organization(user_id=actor_a.user_id, target_org_id=org2_id)
        assert sw_denied.value.code == "auth.no_active_membership"

        # get_user_access_profile for new user (None) & missing user (404)
        blank_prof = await svc.get_user_access_profile(actor=actor_a, target_user_id=None)
        assert blank_prof["user"]["user_id"] == ""
        assert any(o["org_id"] == str(org1_id) for o in blank_prof["manageable_orgs"])

        with pytest.raises(AppError) as missing_u:
            await svc.get_user_access_profile(actor=actor_a, target_user_id=uuid4())
        assert missing_u.value.status_code == 404

        # save_user_access_profile: create user across Org1 + Org2 (superadmin) with custom perms
        member_email = f"staff-{tag}@sec.local"
        created = await svc.save_user_access_profile(
            actor=actor_super,
            target_user_id=None,
            email=member_email,
            full_name="Staff One",
            phone="+20100000001",
            password="StaffPass#123",
            org_assignments=[
                {"org_id": str(org1_id), "role": "member", "job_title": "Analyst", "department": "Ops"},
                {"org_id": str(org2_id), "role": "viewer", "job_title": "Auditor", "department": "Audit"},
            ],
            module_permissions=["contacts:read"],
        )
        staff_uid = UUID(created["user_id"])
        assert created["permissions"] == ["contacts:read"]

        # Duplicate email on create -> 409
        with pytest.raises(AppError) as dup_create:
            await svc.save_user_access_profile(
                actor=actor_a,
                target_user_id=None,
                email=member_email,
                full_name="Dup Staff",
                password="StaffPass#123",
            )
        assert dup_create.value.code == "auth.email_exists"

        # Load existing profile
        loaded = await svc.get_user_access_profile(actor=actor_super, target_user_id=staff_uid)
        assert loaded["user"]["email"] == member_email
        assert str(org1_id) in loaded["memberships_by_org"]
        assert str(org2_id) in loaded["memberships_by_org"]

        # Update existing profile: change password, drop Org2 membership, ignore unauthorized org
        updated = await svc.save_user_access_profile(
            actor=actor_super,
            target_user_id=staff_uid,
            email=member_email,
            full_name="Staff Renamed",
            phone="+20100000009",
            password="NewStaffPass#999",
            org_assignments=[
                {"org_id": str(org1_id), "role": "tenant_admin", "job_title": "Lead", "department": "Ops"},
                {"org_id": str(uuid4()), "role": "viewer"},
            ],
        )
        assert updated["full_name"] == "Staff Renamed"

        # Verify updated password works and Org2 membership was deactivated
        tok_staff = await svc.login(email=member_email, password="NewStaffPass#999", org_slug=f"prof-a-{tag}")
        assert tok_staff["role"] == "tenant_admin"
        staff_orgs = await svc.list_user_organizations(staff_uid)
        assert [o["org_id"] for o in staff_orgs] == [str(org1_id)]

        # Update nonexistent user -> 404
        with pytest.raises(AppError) as upd_missing:
            await svc.save_user_access_profile(
                actor=actor_a,
                target_user_id=uuid4(),
                email="ghost@sec.local",
                full_name="Ghost",
            )
        assert upd_missing.value.status_code == 404

        # create_user_in_org: duplicate member -> 409; adding existing user to Org2 -> succeeds; list_org_users
        with pytest.raises(AppError) as dup_mem:
            await svc.create_user_in_org(
                actor=actor_a,
                email=member_email,
                full_name="Staff",
                password="StaffPass#123",
                role="member",
            )
        assert dup_mem.value.code == "org.member_exists"

        actor_b = OrgContext(user_id=UUID(org2["user_id"]), org_id=org2_id, role="tenant_admin")
        added_existing = await svc.create_user_in_org(
            actor=actor_b,
            email=f"fresh-{tag}@sec.local",
            full_name="Fresh User",
            password="FreshPass#123",
            role="member",
        )
        assert added_existing["email"] == f"fresh-{tag}@sec.local"
        org_users = await svc.list_org_users(org1_id)
        assert len(org_users) >= 2
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_auth_service_api_keys_secrets_and_ui_prefs_edge_cases(migrated_test_db: str) -> None:
    cfg = _make_cfg(migrated_test_db)
    engine = make_async_engine(migrated_test_db, cfg=cfg)
    sf = make_session_factory(engine)
    svc = AuthService(sf, cfg=cfg)
    tag = uuid4().hex[:6]

    try:
        org = await svc.bootstrap_organization(
            org_slug=f"sec-kv-{tag}",
            org_name="KV Corp",
            admin_email=f"kv-{tag}@sec.local",
            admin_name="KV Admin",
            admin_password="Password#1234",
        )
        org_id = UUID(org["org_id"])
        user_id = UUID(org["user_id"])
        actor = OrgContext(user_id=user_id, org_id=org_id, role="tenant_admin")

        # API key create -> list -> authenticate -> revoke -> reject revoked & expired & malformed
        key = await svc.create_api_key(actor=actor, name="CI Bot", scopes=["audit:read"], expires_days=7)
        key_id = UUID(key["id"])
        keys_list = await svc.list_api_keys(org_id)
        assert any(k["id"] == key["id"] and not k["is_revoked"] for k in keys_list)

        ctx_ok = await svc.authenticate_api_key(key["api_key"])
        assert ctx_ok.org_id == org_id and "audit:read" in ctx_ok.permissions

        for bad_key in ("invalid", "sk_test_1234_abc", "sk_live_notavaliduuid_abc"):
            with pytest.raises(AppError) as exc_bad:
                await svc.authenticate_api_key(bad_key)
            assert exc_bad.value.code == "auth.invalid_api_key"

        # Revoke & verify rejection
        rev = await svc.revoke_api_key(actor=actor, key_id=key_id)
        assert rev["id"] == key["id"]
        with pytest.raises(AppError) as exc_rev:
            await svc.authenticate_api_key(key["api_key"])
        assert exc_rev.value.code == "auth.invalid_api_key"

        with pytest.raises(AppError) as exc_missing_key:
            await svc.revoke_api_key(actor=actor, key_id=uuid4())
        assert exc_missing_key.value.code == "api_keys.not_found"

        # Expired key rejection
        key2 = await svc.create_api_key(actor=actor, name="Expiring Bot", scopes=["audit:read"], expires_days=1)
        async with tenant_transaction(org_id, sf) as session:
            await session.execute(
                update(ApiKey)
                .where(ApiKey.id == UUID(key2["id"]))
                .values(expires_at=datetime.now(timezone.utc) - timedelta(hours=1))
            )
        with pytest.raises(AppError) as exc_exp:
            await svc.authenticate_api_key(key2["api_key"])
        assert exc_exp.value.code == "auth.invalid_api_key"

        # Secrets: create -> overwrite existing -> missing 404
        await svc.put_secret(actor=actor, namespace="smtp", secret_key="main", value={"host": "a.local"})
        await svc.put_secret(actor=actor, namespace="smtp", secret_key="main", value={"host": "b.local"})
        assert (await svc.get_secret(org_id=org_id, namespace="smtp", secret_key="main"))["host"] == "b.local"
        with pytest.raises(AppError) as exc_sec:
            await svc.get_secret(org_id=org_id, namespace="smtp", secret_key="missing")
        assert exc_sec.value.status_code == 404

        # UI preferences: default -> update -> missing user 404
        assert (await svc.get_user_ui_preferences(user_id))["navLayout"] == "navbar"
        saved_ui = await svc.update_user_ui_preferences(user_id, {"navLayout": "sidebar", "fontSize": "large"})
        assert saved_ui["navLayout"] == "sidebar" and saved_ui["fontSize"] == "large"

        with pytest.raises(AppError) as exc_ui:
            await svc.update_user_ui_preferences(uuid4(), {"navLayout": "sidebar"})
        assert exc_ui.value.status_code == 404
    finally:
        await engine.dispose()
