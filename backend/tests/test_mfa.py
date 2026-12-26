from uuid import UUID

import pyotp
from sqlalchemy import select

from app.models import OfflineGrant, Protocol, User
from app.services.mfa import decrypt_secret
from tests.conftest import (
    PASSWORD,
    Environment,
    create_asset,
    create_effective_template,
    create_running_protocol,
)


def enroll(env: Environment, username: str) -> str:
    response = env.client.post(
        "/api/auth/mfa/enroll", json={"password": PASSWORD}, headers=env.headers(username)
    )
    assert response.status_code == 200, response.text
    secret = response.json()["manual_secret"]
    assert response.json()["qr_code_data_uri"].startswith("data:image/png;base64,")
    user = env.db.scalar(select(User).where(User.username == username))
    assert user is not None
    assert user.mfa_secret != secret
    assert decrypt_secret(user.mfa_secret) == secret
    return secret


def enable(env: Environment, username: str, secret: str) -> list[str]:
    response = env.client.post(
        "/api/auth/mfa/enable",
        json={"password": PASSWORD, "code": pyotp.TOTP(secret).now()},
        headers=env.headers(username),
    )
    assert response.status_code == 200, response.text
    return response.json()["recovery_codes"]


def login(env: Environment, username: str, device: str, code: str | None = None):
    return env.client.post(
        "/api/auth/login",
        json={"username": username, "password": PASSWORD, "device_id": device, "mfa_code": code},
    )


def test_mfa_login_and_single_use_recovery_code(env: Environment) -> None:
    secret = enroll(env, "author")
    recovery = enable(env, "author", secret)
    assert len(recovery) == 8
    assert login(env, "author", "device-mfa-0001").status_code == 401
    totp_login = login(env, "author", "device-mfa-0002", pyotp.TOTP(secret).now())
    assert totp_login.status_code == 200, totp_login.text
    assert totp_login.json()["offline_grant"]["payload"]["offline_allowed"] is False
    first_recovery = login(env, "author", "device-mfa-0003", recovery[0])
    assert first_recovery.status_code == 200, first_recovery.text
    second_recovery = login(env, "author", "device-mfa-0004", recovery[0])
    assert second_recovery.status_code == 401
    env.db.expire_all()
    grants = env.db.scalars(
        select(OfflineGrant).where(OfflineGrant.user_id == env.users["author"].id)
    ).all()
    assert any(grant.revoked_at is not None for grant in grants)


def test_mfa_is_required_for_protocol_approval(env: Environment) -> None:
    asset = create_asset(env)
    template = create_effective_template(env)
    created = env.client.post(
        "/api/protocols",
        json={"template_id": template["id"], "asset_id": asset["id"]},
        headers=env.headers("author"),
    )
    protocol = created.json()
    env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "in_review"},
        headers=env.headers("author"),
    )
    secret = enroll(env, "approver")
    enable(env, "approver", secret)
    rejected = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert rejected.status_code == 401
    approved = env.client.post(
        f"/api/protocols/{protocol['id']}/status",
        json={"target": "approved", "password": PASSWORD, "mfa_code": pyotp.TOTP(secret).now()},
        headers=env.headers("approver"),
    )
    assert approved.status_code == 200, approved.text
    env.db.expire_all()
    stored = env.db.get(Protocol, UUID(protocol["id"]))
    assert stored is not None
    assert stored.status == "approved"


def test_mfa_blocks_new_offline_package(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    secret = enroll(env, "executor")
    enable(env, "executor", secret)
    response = env.client.post(
        f"/api/protocols/{protocol['id']}/offline-package",
        params={"device_id": "device-executor-0001"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 403
