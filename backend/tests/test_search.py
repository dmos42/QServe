from uuid import UUID

from app.models import Asset, Attachment, RawDataSet, Report
from tests.conftest import Environment, create_running_protocol, template_content
from tests.test_cdc_operations import create_deviation, post_result


def test_search_keyset_paginates_every_asset_without_duplicates(env: Environment) -> None:
    env.db.add_all(
        [
            Asset(
                site_id=env.site.id,
                asset_type="equipment",
                code=f"SEARCH-{index:04d}",
                name="Pagination needle",
                domain="equipment",
                attributes={},
                created_by=env.users["admin"].id,
            )
            for index in range(205)
        ]
    )
    env.db.commit()
    after = None
    codes: list[str] = []
    pages = 0
    while True:
        response = env.client.get(
            "/api/search",
            params={"q": "Pagination needle", "limit": 100, "after": after},
            headers=env.headers("author"),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        codes.extend(item["code"] for item in payload["results"] if item["type"] == "asset")
        pages += 1
        if not payload["has_more"]:
            assert payload["next_after"] is None
            break
        after = payload["next_after"]
        assert after
        assert pages < 10
    assert pages == 3
    assert len(codes) == 205
    assert len(set(codes)) == 205
    assert codes == sorted(codes)
    invalid = env.client.get(
        "/api/search",
        params={"q": "Pagination needle", "after": "not-json"},
        headers=env.headers("author"),
    )
    assert invalid.status_code == 422


def test_search_cursor_crosses_all_document_families(env: Environment) -> None:
    needle = "shared-needle"
    content = template_content()
    content["report"] = {
        "title": {"fr": "Rapport", "en": "Report"},
        "introduction": {"fr": needle, "en": needle},
    }
    content["steps"].append(
        {"key": "notes", "type": "text", "labels": {"fr": "Notes", "en": "Notes"}}
    )
    protocol, asset = create_running_protocol(env, content)
    updated = env.client.put(
        f"/api/assets/{asset['id']}",
        json={"version": 1, "name": needle, "change_reason": "Search fixture"},
        headers=env.headers("author"),
    )
    assert updated.status_code == 200, updated.text
    result = post_result(env, protocol["id"], "notes", needle)
    deviation = create_deviation(env, protocol["id"], "notes", needle)
    report = Report(
        protocol_id=UUID(protocol["id"]),
        version=1,
        language="en",
        status="approved",
        pdf_path="",
        pdf_sha256="0" * 64,
        manifest={"content": {"conclusion": needle}, "content_hash": "1" * 64},
        created_by=env.users["author"].id,
    )
    env.db.add(report)
    env.db.flush()
    attachment = Attachment(
        protocol_id=UUID(protocol["id"]),
        result_id=UUID(result["id"]),
        original_name=f"{needle}.txt",
        stored_name="search-fixture.bin",
        media_type="text/plain",
        size_bytes=1,
        sha256="a" * 64,
        storage_uri="search-fixture.bin",
        created_by=env.users["executor"].id,
    )
    env.db.add(attachment)
    env.db.flush()
    raw = RawDataSet(
        protocol_id=UUID(protocol["id"]),
        result_id=UUID(result["id"]),
        attachment_id=attachment.id,
        format="json",
        unit="C",
        records_uri="search-raw.json",
        records_sha256="b" * 64,
        record_count=1,
        raw_metadata={"note": needle},
        created_by=env.users["executor"].id,
    )
    env.db.add(raw)
    env.db.commit()
    after = None
    found: list[tuple[str, str]] = []
    for _ in range(10):
        response = env.client.get(
            "/api/search",
            params={"q": needle, "limit": 3, "after": after},
            headers=env.headers("author"),
        )
        assert response.status_code == 200, response.text
        payload = response.json()
        found.extend((item["type"], item["id"]) for item in payload["results"])
        if not payload["has_more"]:
            break
        after = payload["next_after"]
    assert len(found) == len(set(found))
    assert {item[0] for item in found} == {
        "asset",
        "protocol",
        "result",
        "deviation",
        "template",
        "report",
        "attachment",
        "raw_data",
    }
    assert ("result", result["id"]) in found
    assert ("deviation", deviation["id"]) in found
    assert ("report", str(report.id)) in found
    assert ("attachment", str(attachment.id)) in found
    assert ("raw_data", str(raw.id)) in found


def test_search_treats_sql_wildcards_as_literal_text(env: Environment) -> None:
    env.db.add_all(
        [
            Asset(
                site_id=env.site.id,
                asset_type="equipment",
                code=code,
                name=code,
                domain="equipment",
                attributes={},
                created_by=env.users["admin"].id,
            )
            for code in ("LITERAL_100", "LITERALX100", "PERCENT-%", "PERCENT-X")
        ]
    )
    env.db.commit()
    underscore = env.client.get(
        "/api/search", params={"q": "LITERAL_100"}, headers=env.headers("author")
    )
    assert underscore.status_code == 200, underscore.text
    assert [item["code"] for item in underscore.json()["results"]] == ["LITERAL_100"]
    percent = env.client.get(
        "/api/search", params={"q": "PERCENT-%"}, headers=env.headers("author")
    )
    assert percent.status_code == 200, percent.text
    assert [item["code"] for item in percent.json()["results"]] == ["PERCENT-%"]
