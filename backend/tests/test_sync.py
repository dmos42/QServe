from uuid import uuid4

from sqlalchemy import select

from app.models import ProtocolResult, SyncBatch, SyncEvent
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
