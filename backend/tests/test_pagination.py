from datetime import UTC, datetime
from uuid import UUID

from app.models import Asset, DocumentTemplate, Protocol, Role, User, UserRole, WorkflowDefinition
from tests.conftest import Environment


def test_list_endpoints_paginate_beyond_500_with_stable_order(env: Environment) -> None:
    now = datetime.now(UTC)
    assets = [
        Asset(
            site_id=env.site.id,
            asset_type="equipment",
            code=f"ASSET-{index:04d}",
            name=f"Asset {index}",
            domain="equipment",
            attributes={},
            created_by=env.users["admin"].id,
        )
        for index in range(505)
    ]
    templates = [
        DocumentTemplate(
            code=f"TEMPLATE-{index:04d}",
            version=1,
            domain="equipment",
            site_id=env.site.id,
            content={},
            content_hash="1" * 64,
            created_by=env.users["admin"].id,
        )
        for index in range(505)
    ]
    workflows = [
        WorkflowDefinition(
            code=f"WORKFLOW-{index:04d}",
            version=1,
            domain="equipment",
            site_id=env.site.id,
            definition={"transitions": {}, "tasks": []},
            content_hash="2" * 64,
            created_by=env.users["admin"].id,
        )
        for index in range(505)
    ]
    env.db.add_all([*assets, *templates, *workflows])
    env.db.flush()
    env.db.add_all(
        [
            Protocol(
                code=f"PROTOCOL-{index:04d}",
                template_id=templates[index].id,
                template_version=1,
                asset_id=assets[index].id,
                site_id=env.site.id,
                domain="equipment",
                content={},
                content_hash="3" * 64,
                created_by=env.users["admin"].id,
                updated_at=now,
            )
            for index in range(505)
        ]
    )
    env.db.commit()

    cases = [
        ("/api/assets", {"site_id": str(env.site.id)}, "ASSET"),
        ("/api/protocols", {}, "PROTOCOL"),
        ("/api/templates", {}, "TEMPLATE"),
        ("/api/workflows", {}, "WORKFLOW"),
    ]
    for path, params, prefix in cases:
        first = env.client.get(path, params=params, headers=env.headers("author"))
        assert first.status_code == 200, first.text
        assert [item["code"] for item in first.json()] == [
            f"{prefix}-{index:04d}" for index in range(500)
        ]

        second = env.client.get(
            path,
            params={**params, "offset": 500, "limit": 500},
            headers=env.headers("author"),
        )
        assert second.status_code == 200, second.text
        assert [item["code"] for item in second.json()] == [
            f"{prefix}-{index:04d}" for index in range(500, 505)
        ]

        empty = env.client.get(
            path, params={**params, "offset": 505}, headers=env.headers("author")
        )
        assert empty.status_code == 200, empty.text
        assert empty.json() == []
        for invalid in ({"offset": -1}, {"limit": 0}, {"limit": 501}):
            response = env.client.get(
                path, params={**params, **invalid}, headers=env.headers("author")
            )
            assert response.status_code == 422, (path, invalid, response.text)


def test_template_and_workflow_scope_is_applied_before_pagination(env: Environment) -> None:
    visible_template = DocumentTemplate(
        code="ZZZ-VISIBLE",
        version=1,
        domain="equipment",
        site_id=env.site.id,
        content={},
        content_hash="1" * 64,
        created_by=env.users["admin"].id,
    )
    visible_workflow = WorkflowDefinition(
        code="ZZZ-VISIBLE",
        version=1,
        domain="equipment",
        site_id=env.site.id,
        definition={"transitions": {}, "tasks": []},
        content_hash="2" * 64,
        created_by=env.users["admin"].id,
    )
    env.db.add_all(
        [
            visible_template,
            visible_workflow,
            *[
                DocumentTemplate(
                    code=f"AAA-HIDDEN-{index:04d}",
                    version=1,
                    domain="other",
                    site_id=env.site.id,
                    content={},
                    content_hash="3" * 64,
                    created_by=env.users["admin"].id,
                )
                for index in range(500)
            ],
            *[
                WorkflowDefinition(
                    code=f"AAA-HIDDEN-{index:04d}",
                    version=1,
                    domain="other",
                    site_id=env.site.id,
                    definition={"transitions": {}, "tasks": []},
                    content_hash="4" * 64,
                    created_by=env.users["admin"].id,
                )
                for index in range(500)
            ],
        ]
    )
    role = Role(name="scoped-list-reader", permissions=["template.read", "workflow.read"])
    user = User(
        username="scoped-list-reader",
        display_name="Scoped list reader",
        password_hash=env.users["author"].password_hash,
        language="en",
    )
    env.db.add_all([role, user])
    env.db.flush()
    env.db.add(
        UserRole(
            user_id=user.id,
            role_id=role.id,
            site_id=env.site.id,
            domain="equipment",
        )
    )
    env.db.commit()

    for path in ("/api/templates", "/api/workflows"):
        response = env.client.get(path, headers=env.headers(user.username))
        assert response.status_code == 200, response.text
        assert [item["code"] for item in response.json()] == ["ZZZ-VISIBLE"]
        assert UUID(response.json()[0]["id"])
