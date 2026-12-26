import hashlib
import io
import json
import zipfile
from pathlib import Path
from uuid import UUID

from pypdf import PdfReader
from sqlalchemy import select

from app.models import Report
from app.services.reports import verify_report_pdf
from tests.conftest import PASSWORD, Environment, create_running_protocol, template_content


def post_result(
    env: Environment, protocol_id: str, step: str, value: object, username: str = "executor"
) -> dict:
    response = env.client.post(
        f"/api/protocols/{protocol_id}/results",
        json={
            "step_key": step,
            "value": value,
            "base_version": 0,
            "device_id": f"device-{username}-0001",
        },
        headers=env.headers(username),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_complete_report_and_inspection_dossier(env: Environment) -> None:
    content = template_content()
    content["report"] = {
        "title": {"fr": "Rapport IQ/OQ contrôlé", "en": "Controlled IQ/OQ report"},
        "introduction": {
            "fr": "Introduction bilingue contrôlée",
            "en": "Controlled bilingual introduction",
        },
    }
    protocol, asset = create_running_protocol(env, content)
    protocol_id = protocol["id"]
    temperature = post_result(env, protocol_id, "temperature", 21.5)
    pressure = post_result(env, protocol_id, "pressure", 2)
    visual = post_result(env, protocol_id, "visual", "KO")
    assert visual["acceptance_status"] == "non_conformant"
    verification = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": pressure["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert verification.status_code == 201, verification.text
    deviation = env.client.post(
        "/api/deviations",
        json={
            "protocol_id": protocol_id,
            "step_key": "visual",
            "description": "Visual defect observed",
            "impact": {"result": True, "equipment": False, "product": False},
            "justification": "Defect limited to exterior coating",
        },
        headers=env.headers("executor"),
    )
    assert deviation.status_code == 201, deviation.text
    deviation_id = deviation.json()["id"]
    review = env.client.post(
        f"/api/deviations/{deviation_id}/review",
        json={"target": "approved", "reason": "=2+2", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert review.status_code == 200, review.text
    upload = env.client.post(
        "/api/attachments",
        data={"protocol_id": protocol_id, "result_id": temperature["id"]},
        files={
            "file": ("raw-logger.csv", b"time,temperature\n2026-01-01T00:00:00Z,21.5\n", "text/csv")
        },
        headers=env.headers("executor"),
    )
    assert upload.status_code == 201, upload.text
    response = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "results_review"},
        headers=env.headers("executor"),
    )
    assert response.status_code == 200, response.text
    response = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "report_draft"},
        headers=env.headers("reviewer"),
    )
    assert response.status_code == 200, response.text
    created = env.client.post(
        f"/api/reports/protocols/{protocol_id}",
        json={"language": "fr", "conclusion": "Non conforme avec écart approuvé"},
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    report = created.json()
    assert report["proposed_conclusion"]["code"] == "non_conformant_with_approved_deviation"
    assert report["proposed_conclusion"]["label"] == "Non conforme avec écart approuvé"
    listing = env.client.get(
        f"/api/reports/protocols/{protocol_id}", headers=env.headers("author")
    )
    assert listing.status_code == 200, listing.text
    assert [item["id"] for item in listing.json()] == [report["id"]]
    closed = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "closed", "reason": "Qualification review completed", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert closed.status_code == 200, closed.text
    assert closed.json()["status"] == "closed"
    asset_detail = env.client.get(f"/api/assets/{asset['id']}", headers=env.headers("approver"))
    assert asset_detail.json()["qualification_status"] == "qualified"
    assert asset_detail.json()["qualification_due_at"] is not None
    stored = env.db.scalar(select(Report).where(Report.id == UUID(report["id"])))
    assert stored is not None
    verification_result = verify_report_pdf(env.db, stored)
    assert verification_result["valid"], verification_result
    assert "raw-logger.csv" in verification_result["attachments"]
    pdf_response = env.client.get(
        f"/api/reports/{report['id']}/pdf", headers=env.headers("auditor")
    )
    assert pdf_response.status_code == 200, pdf_response.text
    reader = PdfReader(io.BytesIO(pdf_response.content))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    assert "Approver" in text
    assert "approval" in text
    assert "Rapport IQ/OQ contrôlé" in text
    assert "Introduction bilingue contrôlée" in text
    assert "Conclusion proposée par le système" in text
    assert "Non conforme avec écart approuvé" in text
    assert "raw-logger.csv" in reader.attachments
    dossier = env.client.get(f"/api/reports/{report['id']}/dossier", headers=env.headers("auditor"))
    assert dossier.status_code == 200, dossier.text
    with zipfile.ZipFile(io.BytesIO(dossier.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        for name, expected_hash in manifest["files"].items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected_hash
        assert "report/report.pdf" in archive.namelist()
        assert "audit/audit.json" in archive.namelist()
        audit_csv = archive.read("audit/audit.csv").decode("utf-8-sig")
        assert "'=2+2" in audit_csv
        audit_json = json.loads(archive.read("audit/audit.json"))
        assert any(item["reason"] == "=2+2" for item in audit_json)
        assert any(name.startswith("originals/") for name in archive.namelist())


def test_open_deviation_prevents_closure(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    protocol_id = protocol["id"]
    post_result(env, protocol_id, "temperature", 20)
    pressure = post_result(env, protocol_id, "pressure", 2)
    post_result(env, protocol_id, "visual", "OK")
    verification = env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": pressure["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    assert verification.status_code == 201
    deviation = env.client.post(
        "/api/deviations",
        json={
            "protocol_id": protocol_id,
            "step_key": "temperature",
            "description": "Open deviation",
            "impact": {},
            "justification": "Pending assessment",
        },
        headers=env.headers("executor"),
    )
    assert deviation.status_code == 201
    env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "results_review"},
        headers=env.headers("executor"),
    )
    env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "report_draft"},
        headers=env.headers("reviewer"),
    )
    created = env.client.post(
        f"/api/reports/protocols/{protocol_id}",
        json={"language": "en", "conclusion": "Pending deviation"},
        headers=env.headers("author"),
    )
    assert created.status_code == 201, created.text
    closed = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "closed", "reason": "Qualification review completed", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert closed.status_code == 409
    assert "deviation" in closed.json()["detail"].lower()


def test_report_tamper_is_detected(env: Environment) -> None:
    protocol, _ = create_running_protocol(env)
    protocol_id = protocol["id"]
    post_result(env, protocol_id, "temperature", 20)
    pressure = post_result(env, protocol_id, "pressure", 2)
    post_result(env, protocol_id, "visual", "OK")
    env.client.post(
        "/api/signatures",
        json={
            "entity_type": "result",
            "entity_id": pressure["id"],
            "meaning": "verification",
            "password": PASSWORD,
        },
        headers=env.headers("second"),
    )
    env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "results_review"},
        headers=env.headers("executor"),
    )
    env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "report_draft"},
        headers=env.headers("reviewer"),
    )
    created = env.client.post(
        f"/api/reports/protocols/{protocol_id}",
        json={"language": "en", "conclusion": "Conformant"},
        headers=env.headers("author"),
    )
    report_id = created.json()["id"]
    closed = env.client.post(
        f"/api/protocols/{protocol_id}/status",
        json={"target": "closed", "reason": "Qualification review completed", "password": PASSWORD},
        headers=env.headers("approver"),
    )
    assert closed.status_code == 200, closed.text
    stored = env.db.scalar(select(Report).where(Report.id == UUID(report_id)))
    assert stored is not None
    path = Path(stored.pdf_path)
    original = path.read_bytes()
    path.write_bytes(original + b"tamper")
    env.db.expire_all()
    verification = verify_report_pdf(env.db, stored)
    assert not verification["hash_valid"]
    assert not verification["valid"]
    path.write_bytes(original)
