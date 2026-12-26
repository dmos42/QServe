from typing import Any
from uuid import uuid4

from app.audit import ZERO_HASH
from app.canonical import chain_hash
from app.models import utcnow
from tests.conftest import Environment


class SyncFactory:
    def __init__(self, env: Environment, username: str = "executor") -> None:
        self.env = env
        self.username = username
        self.device_id = f"device-{username}-0001"
        self.previous_hash = ZERO_HASH

    def event(
        self, protocol_id: str, entity_type: str, payload: dict[str, Any], base_version: int = 0
    ) -> dict[str, Any]:
        body = {
            "id": str(uuid4()),
            "entity_type": entity_type,
            "entity_id": protocol_id,
            "base_version": base_version,
            "payload": payload,
            "device_time": utcnow().isoformat(),
            "previous_client_hash": self.previous_hash,
        }
        client_hash = chain_hash(self.previous_hash, body)
        self.previous_hash = client_hash
        return {**body, "client_hash": client_hash}

    def send(self, events: list[dict[str, Any]], key: str | None = None) -> Any:
        return self.env.client.post(
            "/api/sync",
            json={
                "idempotency_key": key or str(uuid4()),
                "device_id": self.device_id,
                "events": events,
            },
            headers=self.env.headers(self.username),
        )


def download_package(env: Environment, protocol_id: str, username: str = "executor") -> None:
    device_id = f"device-{username}-0001"
    response = env.client.post(
        f"/api/protocols/{protocol_id}/offline-package",
        params={"device_id": device_id},
        headers=env.headers(username),
    )
    assert response.status_code == 201, response.text
