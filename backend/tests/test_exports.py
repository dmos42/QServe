import io
from datetime import UTC, datetime, timedelta

from openpyxl import load_workbook
from sqlalchemy import select

from app.models import Asset
from tests.conftest import Environment, create_asset, create_running_protocol


def test_asset_exports_neutralize_formula_cells(env: Environment) -> None:
    create_asset(env, code="=1+1")
    csv_response = env.client.get(
        "/api/exports/assets",
        params={"site_id": str(env.site.id), "format": "csv"},
        headers=env.headers("author"),
    )
    assert csv_response.status_code == 200, csv_response.text
    assert "'=1+1" in csv_response.text
    xlsx_response = env.client.get(
        "/api/exports/assets",
        params={"site_id": str(env.site.id), "format": "xlsx"},
        headers=env.headers("author"),
    )
    assert xlsx_response.status_code == 200, xlsx_response.text
    workbook = load_workbook(io.BytesIO(xlsx_response.content))
    assert workbook.active["A2"].value == "'=1+1"


def test_protocol_and_requalification_exports_contain_rows(env: Environment) -> None:
    create_running_protocol(env)
    response = env.client.get(
        "/api/exports/protocols", params={"format": "xlsx"}, headers=env.headers("author")
    )
    assert response.status_code == 200, response.text
    workbook = load_workbook(io.BytesIO(response.content))
    assert workbook.active.max_row >= 2
    asset = env.db.scalar(select(Asset).where(Asset.code == "EQ-001"))
    assert asset is not None
    asset.qualification_due_at = datetime.now(UTC) - timedelta(days=1)
    env.db.commit()
    alerts = env.client.get(
        "/api/exports/requalification", params={"format": "csv"}, headers=env.headers("author")
    )
    assert alerts.status_code == 200, alerts.text
    assert "requalification" in alerts.text
    assert "EQ-001" in alerts.text
