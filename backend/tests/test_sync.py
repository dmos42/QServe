from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models import OfflineGrant, OfflinePackage, ProtocolResult, SyncBatch, SyncEvent, utcnow
from app.services.signing import get_signing_service
from tests.conftest import Environment, create_running_protocol
from tests.sync_helpers import SyncFactory, download_package


def test_sync_accepts_once_and_replays_receipt(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    factory = SyncFactory(env)
    event = factory.event(
        protocol["id"], "result", {"step_key": "temperature", "value": 20, "is_complete": True}
    )
    key = str(uuid4())
    response = factory.send([event], key)
    assert response.status_code == 200, response.text
    body = response.json()
    signature = body.pop("receipt_signature")
    assert get_signing_service().verify_value(body, signature)
    assert body["resource_map"][event["id"]]["entity_type"] == "result"
    assert body["resource_map"][event["id"]]["server_id"]
    replay = factory.send([event], key)
    assert replay.status_code == 200, replay.text
    assert replay.json()["replayed"] is True
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 1
    assert len(env.db.scalars(select(SyncEvent)).all()) == 1
    assert len(env.db.scalars(select(SyncBatch)).all()) == 1


def test_sync_receipt_replay_is_scoped_to_user_and_device(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    first = SyncFactory(env)
    event = first.event(
        protocol["id"], "result", {"step_key": "temperature", "value": 20, "is_complete": True}
    )
    key = str(uuid4())
    accepted = first.send([event], key)
    assert accepted.status_code == 200, accepted.text
    env.login("second", device_id=first.device_id)
    other = SyncFactory(env, "second")
    other.device_id = first.device_id

    replay = other.send([event], key)

    assert replay.status_code == 403, replay.text
    assert "receipt_signature" not in replay.json()
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 1


def test_sync_rejects_tampered_hash_without_partial_write(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    factory = SyncFactory(env)
    event = factory.event(
        protocol["id"], "result", {"step_key": "temperature", "value": 20, "is_complete": True}
    )
    event["client_hash"] = "0" * 64
    response = factory.send([event])
    assert response.status_code == 422, response.text
    assert response.json()["accepted_event_ids"] == []
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 0
    assert len(env.db.scalars(select(SyncEvent)).all()) == 0


def test_concurrent_devices_conflict_without_overwrite(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"], "executor")
    download_package(env, protocol["id"], "second")
    first = SyncFactory(env, "executor")
    second = SyncFactory(env, "second")
    first_response = first.send(
        [
            first.event(
                protocol["id"],
                "result",
                {"step_key": "temperature", "value": 20, "is_complete": True},
            )
        ]
    )
    assert first_response.status_code == 200, first_response.text
    conflict = second.send(
        [
            second.event(
                protocol["id"],
                "result",
                {"step_key": "temperature", "value": 24, "is_complete": True},
            )
        ]
    )
    assert conflict.status_code == 409, conflict.text
    assert conflict.json()["accepted_event_ids"] == []
    results = env.db.scalars(select(ProtocolResult)).all()
    assert len(results) == 1
    assert results[0].value["data"] == 20


def test_batch_is_atomic_when_later_event_conflicts(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    factory = SyncFactory(env)
    first = factory.event(
        protocol["id"], "result", {"step_key": "temperature", "value": 20, "is_complete": True}
    )
    second = factory.event(
        protocol["id"],
        "result",
        {"step_key": "pressure", "value": 2, "is_complete": True},
        base_version=99,
    )
    response = factory.send([first, second])
    assert response.status_code == 409, response.text
    assert response.json()["accepted_event_ids"] == []
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 0
    assert len(env.db.scalars(select(SyncEvent)).all()) == 0


def test_sync_requires_valid_offline_package(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    factory = SyncFactory(env)
    response = factory.send(
        [
            factory.event(
                protocol["id"],
                "result",
                {"step_key": "temperature", "value": 20, "is_complete": True},
            )
        ]
    )
    assert response.status_code == 409
    assert response.json()["failures"][0]["code"] == "offline_package_required"


def test_multi_day_offline_access_enforces_grant_and_package_expiry(
    env: Environment, monkeypatch: pytest.MonkeyPatch
) -> None:
    protocol, _ = create_running_protocol(env)
    env.login("executor")
    grant = env.db.scalars(
        select(OfflineGrant)
        .where(OfflineGrant.user_id == env.users["executor"].id)
        .order_by(OfflineGrant.issued_at.desc())
    ).first()
    assert grant is not None
    issued_at = grant.issued_at
    monkeypatch.setattr(
        "app.routers.protocols.utcnow", lambda: issued_at + timedelta(hours=1)
    )
    download_package(env, protocol["id"])
    factory = SyncFactory(env)

    monkeypatch.setattr(
        "app.routers.sync.utcnow", lambda: issued_at + timedelta(hours=167)
    )
    first = factory.event(
        protocol["id"], "result", {"step_key": "temperature", "value": 20, "is_complete": True}
    )
    accepted = factory.send([first])
    assert accepted.status_code == 200, accepted.text

    monkeypatch.setattr(
        "app.routers.sync.utcnow", lambda: issued_at + timedelta(hours=168, minutes=30)
    )
    second = factory.event(
        protocol["id"], "result", {"step_key": "pressure", "value": 2, "is_complete": True}
    )
    expired_grant = factory.send([second])
    assert expired_grant.status_code == 409, expired_grant.text
    assert expired_grant.json()["failures"][0]["code"] == "offline_grant_required"

    factory.previous_hash = first["client_hash"]
    monkeypatch.setattr(
        "app.routers.sync.utcnow", lambda: issued_at + timedelta(hours=169, minutes=30)
    )
    third = factory.event(
        protocol["id"], "result", {"step_key": "visual", "value": "OK", "is_complete": True}
    )
    expired_package = factory.send([third])
    assert expired_package.status_code == 409, expired_package.text
    assert expired_package.json()["failures"][0]["code"] == "offline_package_required"
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 1


def test_revoked_latest_grant_does_not_fall_back_to_an_older_grant(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    env.login("executor")
    grants = env.db.scalars(
        select(OfflineGrant)
        .where(OfflineGrant.user_id == env.users["executor"].id)
        .order_by(OfflineGrant.issued_at.desc())
    ).all()
    assert len(grants) >= 2
    grants[0].revoked_at = utcnow()
    env.db.commit()
    factory = SyncFactory(env)

    response = factory.send(
        [
            factory.event(
                protocol["id"],
                "result",
                {"step_key": "temperature", "value": 20, "is_complete": True},
            )
        ]
    )

    assert response.status_code == 409, response.text
    assert response.json()["failures"][0]["code"] == "offline_grant_required"
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 0


def test_revoked_latest_package_does_not_fall_back_to_an_older_package(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    download_package(env, protocol["id"])
    packages = env.db.scalars(
        select(OfflinePackage)
        .where(OfflinePackage.user_id == env.users["executor"].id)
        .order_by(OfflinePackage.issued_at.desc())
    ).all()
    assert len(packages) >= 2
    packages[0].revoked_at = utcnow()
    env.db.commit()
    factory = SyncFactory(env)

    response = factory.send(
        [
            factory.event(
                protocol["id"],
                "result",
                {"step_key": "temperature", "value": 20, "is_complete": True},
            )
        ]
    )

    assert response.status_code == 409, response.text
    assert response.json()["failures"][0]["code"] == "offline_package_required"
    assert len(env.db.scalars(select(ProtocolResult)).all()) == 0


def test_offline_approval_is_forbidden(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    download_package(env, protocol["id"])
    factory = SyncFactory(env)
    event = factory.event(
        protocol["id"],
        "protocol",
        {"target": "closed", "reason": "Offline approval"},
        base_version=1,
    )
    response = factory.send([event])
    assert response.status_code == 403
    assert response.json()["failures"][0]["code"] == "offline_approval_forbidden"
