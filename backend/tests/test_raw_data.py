import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.models import RawDataSet
from app.services.backup import verify_archive
from tests.conftest import Environment, create_running_protocol


def upload(
    env: Environment,
    protocol_id: str,
    filename: str,
    data: bytes,
    format: str,
    unit: str = "C",
    result_id: str | None = None,
):
    form = {"protocol_id": protocol_id, "format": format, "unit": unit}
    if result_id:
        form["result_id"] = result_id
    return env.client.post(
        "/api/raw-data",
        data=form,
        files={"file": (filename, data, "application/octet-stream")},
        headers=env.headers("executor"),
    )


def test_csv_raw_data_is_normalized_linked_and_paginated(
    env: Environment, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    protocol, _ = create_running_protocol(env)
    result = env.client.post(
        f"/api/protocols/{protocol['id']}/results",
        json={"step_key": "temperature", "value": 20, "base_version": 0},
        headers=env.headers("executor"),
    )
    assert result.status_code == 201, result.text
    data = "timestamp,value,unit\n2025-01-01T00:00:00Z,20.5,°C\n2025-01-01T00:01:00+00:00,21.0,°C\n".encode()
    response = upload(env, protocol["id"], "logger.csv", data, "csv", result_id=result.json()["id"])
    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["record_count"] == 2
    assert payload["unit"] == "C"
    assert payload["result_id"] == result.json()["id"]
    listing = env.client.get(
        "/api/raw-data",
        params={"protocol_id": protocol["id"]},
        headers=env.headers("executor"),
    )
    assert listing.status_code == 200, listing.text
    assert [item["id"] for item in listing.json()] == [payload["id"]]
    records = env.client.get(
        f"/api/raw-data/{payload['id']}/records",
        params={"offset": 1, "limit": 1},
        headers=env.headers("executor"),
    )
    assert records.status_code == 200, records.text
    assert records.json()["total"] == 2
    assert records.json()["records"][0]["value"] == 21.0
    source = env.client.get(
        f"/api/raw-data/{payload['id']}/source", headers=env.headers("executor")
    )
    assert source.status_code == 200
    assert source.content == data
    monkeypatch.setattr(get_settings(), "maintenance_mode", True)
    backup = env.client.post("/api/admin/backups", headers=env.headers("admin"))
    assert backup.status_code == 201, backup.text
    content = env.client.get(
        f"/api/admin/backups/{backup.json()['id']}/content", headers=env.headers("admin")
    ).content
    encrypted = tmp_path / "backup.qserve"
    encrypted.write_bytes(content)
    manifest = verify_archive(encrypted, tmp_path / "content", get_settings())
    assert any(name.startswith("storage/raw-data/") for name in manifest["files"])


def test_invalid_raw_data_is_rejected_without_partial_records(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    wrong_unit = upload(
        env,
        protocol["id"],
        "logger.csv",
        b"timestamp,value,unit\n2025-01-01T00:00:00Z,20,%\n",
        "csv",
    )
    assert wrong_unit.status_code == 422
    decreasing = upload(
        env,
        protocol["id"],
        "logger.csv",
        b"timestamp,value,unit\n2025-01-01T00:01:00Z,20,C\n2025-01-01T00:00:00Z,21,C\n",
        "csv",
    )
    assert decreasing.status_code == 422
    dtd = upload(
        env,
        protocol["id"],
        "logger.xml",
        b"<!DOCTYPE x [<!ENTITY xxe SYSTEM 'file:///etc/passwd'>]><records><record timestamp='2025-01-01T00:00:00Z' value='20' unit='C'>&xxe;</record></records>",
        "xml",
    )
    assert dtd.status_code == 422
    env.db.expire_all()
    assert env.db.scalars(select(RawDataSet)).all() == []


def test_json_and_xml_formats_are_supported(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    json_data = json.dumps(
        {"records": [{"time": "2025-01-01T00:00:00Z", "reading": 4.5, "u": "hPa"}]}
    ).encode()
    json_response = env.client.post(
        "/api/raw-data",
        data={
            "protocol_id": protocol["id"],
            "format": "json",
            "unit": "hPa",
            "timestamp_column": "time",
            "value_column": "reading",
            "unit_column": "u",
        },
        files={"file": ("logger.json", json_data, "application/json")},
        headers=env.headers("executor"),
    )
    assert json_response.status_code == 201, json_response.text
    xml_data = (
        b"<records><record timestamp='2025-01-01T00:00:00Z' value='4.5' unit='hPa'/></records>"
    )
    xml_response = upload(env, protocol["id"], "logger.xml", xml_data, "xml", unit="hPa")
    assert xml_response.status_code == 201, xml_response.text
    env.db.expire_all()
    stored = env.db.scalars(select(RawDataSet)).all()
    assert len(stored) == 2
    assert all(item.record_count == 1 for item in stored)
