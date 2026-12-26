import base64
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, select

from app.db import engine
from app.models import AuthSession, OfflineGrant, Site
from app.routers import auth as auth_router
from app.services.signing import get_signing_service
from tests.conftest import PASSWORD, Environment


def test_login_refresh_rotation_and_logout(env: Environment) -> None:
    login = env.login("author", device_id="device-refresh-0001")
    signer = get_signing_service()
    grant = login["offline_grant"]
    assert signer.verify_value(grant["payload"], grant["signature"])
    assert login["public_key"]["value"] == signer.public_key_base64()
    refresh_token = login["refresh_token"]
    response = env.client.post(
        "/api/auth/refresh",
        json={"refresh_token": refresh_token, "device_id": "device-refresh-0001"},
    )
    assert response.status_code == 200, response.text
    rotated = response.json()
    assert rotated["refresh_token"] != refresh_token
    reuse = env.client.post(
        "/api/auth/refresh",
        json={"refresh_token": refresh_token, "device_id": "device-refresh-0001"},
    )
    assert reuse.status_code == 401
    response = env.client.post(
        "/api/auth/logout", headers={"Authorization": f"Bearer {rotated['access_token']}"}
    )
    assert response.status_code == 204
    me = env.client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {rotated['access_token']}"}
    )
    assert me.status_code == 401


def test_login_releases_connection_during_password_verification(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    verify_password = auth_router.verify_password
    checked_out: list[int] = []

    def checking_verify(password_hash: str, password: str) -> bool:
        checked_out.append(engine.pool.checkedout())
        return verify_password(password_hash, password)

    monkeypatch.setattr(auth_router, "verify_password", checking_verify)
    response = env.client.post(
        "/api/auth/login",
        json={
            "username": "author",
            "password": PASSWORD,
            "device_id": "device-connection-release",
        },
    )
    assert response.status_code == 200, response.text
    assert checked_out == [0]


def test_read_only_authentication_does_not_update_session(env: Environment) -> None:
    updates: list[str] = []

    def capture_update(*args: object) -> None:
        statement = str(args[2])
        if statement.lstrip().upper().startswith("UPDATE AUTH_SESSIONS"):
            updates.append(statement)

    event.listen(engine, "before_cursor_execute", capture_update)
    try:
        response = env.client.get("/api/sites", headers=env.headers("author"))
    finally:
        event.remove(engine, "before_cursor_execute", capture_update)
    assert response.status_code == 200, response.text
    assert updates == []


def test_login_lockout(env: Environment) -> None:
    for _ in range(5):
        response = env.client.post(
            "/api/auth/login",
            json={
                "username": "author",
                "password": "wrong-password",
                "device_id": "device-lockout-001",
            },
        )
        assert response.status_code == 401
    response = env.client.post(
        "/api/auth/login",
        json={"username": "author", "password": PASSWORD, "device_id": "device-lockout-001"},
    )
    assert response.status_code == 423


def test_only_token_hashes_are_stored(env: Environment) -> None:
    login = env.login("author", device_id="device-hashes-0001")
    session = env.db.scalar(
        select(AuthSession).where(AuthSession.device_id == "device-hashes-0001")
    )
    assert session is not None
    assert session.access_token_hash != login["access_token"]
    assert session.refresh_token_hash != login["refresh_token"]
    assert login["access_token"] not in str(session.access_token_hash)
    grant = env.db.scalar(
        select(OfflineGrant).where(OfflineGrant.device_id == "device-hashes-0001")
    )
    assert grant is not None
    assert grant.signature


def test_offline_grant_tamper_is_detected(env: Environment) -> None:
    login = env.login("author", device_id="device-tamper-0001")
    grant = login["offline_grant"]
    payload = dict(grant["payload"])
    payload["device_id"] = "another-device"
    assert not get_signing_service().verify_value(payload, grant["signature"])
    invalid_signature = base64.b64encode(b"0" * 64).decode()
    assert not get_signing_service().verify_value(grant["payload"], invalid_signature)


def test_site_listing_is_limited_to_active_user_scopes(env: Environment) -> None:
    other_site = Site(code="LYON", name="Lyon")
    env.db.add(other_site)
    env.db.commit()

    response = env.client.get("/api/sites", headers=env.headers("author"))

    assert response.status_code == 200, response.text
    assert [site["code"] for site in response.json()] == ["PARIS"]
    admin_response = env.client.get("/api/sites", headers=env.headers("admin"))
    assert admin_response.status_code == 200, admin_response.text
    assert {site["code"] for site in admin_response.json()} == {"PARIS", "LYON"}


def test_asset_children_respect_domain_scope(env: Environment) -> None:
    env.users["author"].roles[0].domain = "equipment"
    env.db.commit()
    parent_response = env.client.post(
        "/api/assets",
        json={
            "site_id": str(env.site.id),
            "asset_type": "equipment",
            "code": "PARENT",
            "name": "Parent",
            "domain": "equipment",
            "attributes": {},
        },
        headers=env.headers("admin"),
    )
    assert parent_response.status_code == 201, parent_response.text
    parent = parent_response.json()
    for code, domain in (("CHILD-EQ", "equipment"), ("CHILD-UTIL", "utilities")):
        response = env.client.post(
            "/api/assets",
            json={
                "site_id": str(env.site.id),
                "parent_id": parent["id"],
                "asset_type": "instrument",
                "code": code,
                "name": code,
                "domain": domain,
                "attributes": {},
            },
            headers=env.headers("admin"),
        )
        assert response.status_code == 201, response.text

    response = env.client.get(f"/api/assets/{parent['id']}", headers=env.headers("author"))

    assert response.status_code == 200, response.text
    assert [child["code"] for child in response.json()["children"]] == ["CHILD-EQ"]


def test_expired_site_assignment_hides_site(env: Environment) -> None:
    env.users["author"].roles[0].expires_at = datetime.now(UTC) - timedelta(minutes=1)
    env.db.commit()

    response = env.client.get("/api/sites", headers=env.headers("author"))

    assert response.status_code == 200, response.text
    assert response.json() == []


def test_role_scope_is_enforced(env: Environment) -> None:
    response = env.client.post(
        "/api/sites", json={"code": "X", "name": "Forbidden"}, headers=env.headers("author")
    )
    assert response.status_code == 403
    response = env.client.post(
        "/api/assets",
        json={
            "site_id": str(env.site.id),
            "asset_type": "equipment",
            "code": "FORBIDDEN",
            "name": "Forbidden",
            "domain": "equipment",
            "attributes": {},
        },
        headers=env.headers("auditor"),
    )
    assert response.status_code == 403
