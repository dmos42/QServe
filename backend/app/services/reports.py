import csv
import hashlib
import io
import os
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from fastapi import HTTPException
from jinja2 import Environment
from pypdf import PdfReader
from pypdf.generic import DictionaryObject
from sqlalchemy import select
from sqlalchemy.orm import Session
from weasyprint import HTML
from weasyprint import Attachment as PdfAttachment

from app.audit import record_audit
from app.canonical import canonical_json, hash_value
from app.config import get_settings
from app.dependencies import AuthContext, user_has_permission
from app.models import (
    Attachment,
    Deviation,
    DeviationStatus,
    Protocol,
    ProtocolResult,
    Report,
    Signature,
    utcnow,
)
from app.routers.protocols import deviation_payload
from app.schemas import asset_payload, protocol_payload, template_payload
from app.services.concurrency import lock_protocol
from app.services.execution import assert_required_attachments, result_payload
from app.services.signatures import signature_payload
from app.services.signing import get_signing_service
from app.services.spreadsheet import spreadsheet_cell
from app.services.traceability import (
    build_related_entities,
    load_related_audit_events,
    load_related_signatures,
)

TEMPLATE = """<!doctype html>
<html lang="{{ language }}">
<head>
<meta charset="utf-8">
<title>{{ content.protocol.code }} — QServe</title>
<meta name="author" content="QServe">
<meta name="description" content="Qualification report {{ content.protocol.code }} version {{ report.version }}">
<meta name="dcterms.created" content="{{ report.created_at.isoformat() }}">
<meta name="dcterms.modified" content="{{ now }}">
<style>
@page { size: A4; margin: 18mm 16mm 20mm 16mm; @bottom-center { content: "QServe — " counter(page) " / " counter(pages); font-size: 8pt; color: #475569; } }
body { font-family: "DejaVu Sans", sans-serif; font-size: 9pt; color: #0f172a; line-height: 1.45; }
h1 { font-size: 20pt; color: #123b5d; } h2 { font-size: 13pt; color: #123b5d; border-bottom: 1px solid #94a3b8; padding-bottom: 4px; margin-top: 20px; }
table { width: 100%; border-collapse: collapse; margin: 8px 0 14px; } th, td { border: 1px solid #94a3b8; padding: 5px; text-align: left; vertical-align: top; overflow-wrap: anywhere; }
th { background: #e2e8f0; } .meta { color: #475569; } .conformant { color: #166534; font-weight: bold; } .non_conformant { color: #991b1b; font-weight: bold; }
.signature { font-size: 8pt; } .hash { font-family: monospace; font-size: 7pt; overflow-wrap: anywhere; }
</style>
</head>
<body>
<h1>{{ report_title }}</h1>
<p class="meta">{{ labels.report_id }} : {{ report.id }} — {{ labels.version }} : {{ report.version }} — {{ labels.generated_at }} : {{ now }}</p>
<p>{{ report_introduction }}</p>
<h2>{{ labels.identification }}</h2>
<table>
<tr><th>{{ labels.protocol }}</th><td>{{ content.protocol.code }} ({{ labels.version }} {{ content.protocol.version }})</td></tr>
<tr><th>{{ labels.asset }}</th><td>{{ content.asset.code }} — {{ content.asset.name }}</td></tr>
<tr><th>{{ labels.site }}</th><td>{{ content.protocol.site_id }}</td></tr>
<tr><th>{{ labels.template }}</th><td>{{ content.template.code }} — {{ labels.version }} {{ content.template.version }} — {{ content.template.content_hash }}</td></tr>
<tr><th>{{ labels.content_hash }}</th><td class="hash">{{ report.manifest.content_hash }}</td></tr>
</table>
<h2>{{ labels.results }}</h2>
<table><thead><tr><th>{{ labels.step }}</th><th>{{ labels.value }}</th><th>{{ labels.result }}</th><th>{{ labels.version }}</th><th>{{ labels.correction }}</th></tr></thead><tbody>
{% for result in content.results %}<tr><td>{{ result.step_key }}</td><td>{{ result.value.data }}</td><td class="{{ result.acceptance_status }}">{{ result.acceptance_status }}</td><td>{{ result.version }}</td><td>{{ result.correction_reason or "" }}</td></tr>{% endfor %}
</tbody></table>
<h2>{{ labels.deviations }}</h2>
<table><thead><tr><th>{{ labels.step }}</th><th>{{ labels.description }}</th><th>{{ labels.status }}</th><th>{{ labels.justification }}</th></tr></thead><tbody>
{% for deviation in content.deviations %}<tr><td>{{ deviation.step_key or "" }}</td><td>{{ deviation.description }}</td><td>{{ deviation.status }}</td><td>{{ deviation.justification }}</td></tr>{% endfor %}
</tbody></table>
<h2>{{ labels.proposed_conclusion }}</h2><p>{{ content.proposed_conclusion.label }}</p>
<h2>{{ labels.conclusion }}</h2><p>{{ content.conclusion }}</p>
<h2>{{ labels.signatures }}</h2>
<table class="signature"><thead><tr><th>{{ labels.meaning }}</th><th>{{ labels.signer }}</th><th>{{ labels.signed_at }}</th><th>{{ labels.record_hash }}</th></tr></thead><tbody>
{% for signature in signatures %}<tr><td>{{ signature.manifest.meaning }}</td><td>{{ signature.manifest.signer.name }} ({{ signature.manifest.signer.username }})</td><td>{{ signature.manifest.signed_at }}</td><td class="hash">{{ signature.record_hash }}</td></tr>{% endfor %}
</tbody></table>
<h2>{{ labels.attachments }}</h2>
<table><thead><tr><th>{{ labels.filename }}</th><th>SHA-256</th><th>{{ labels.size }}</th></tr></thead><tbody>
{% for attachment in content.attachments %}<tr><td>{{ attachment.original_name }}</td><td class="hash">{{ attachment.sha256 }}</td><td>{{ attachment.size_bytes }}</td></tr>{% endfor %}
</tbody></table>
</body></html>"""

LABELS = {
    "fr": {
        "title": "Rapport de qualification / validation",
        "report_id": "Identifiant du rapport",
        "version": "Version",
        "generated_at": "Généré le",
        "identification": "Identification",
        "protocol": "Protocole",
        "asset": "Équipement",
        "site": "Site",
        "template": "Modèle",
        "content_hash": "Empreinte du contenu",
        "results": "Résultats",
        "step": "Étape",
        "value": "Valeur",
        "result": "Résultat",
        "correction": "Correction",
        "deviations": "Écarts",
        "description": "Description",
        "status": "Statut",
        "justification": "Justification",
        "proposed_conclusion": "Conclusion proposée par le système",
        "conclusion": "Conclusion validée par le rédacteur",
        "signatures": "Signatures",
        "meaning": "Sens",
        "signer": "Signataire",
        "signed_at": "Date et heure",
        "record_hash": "Empreinte signée",
        "attachments": "Pièces jointes et données brutes",
        "filename": "Fichier",
        "size": "Taille",
    },
    "en": {
        "title": "Qualification / validation report",
        "report_id": "Report ID",
        "version": "Version",
        "generated_at": "Generated at",
        "identification": "Identification",
        "protocol": "Protocol",
        "asset": "Asset",
        "site": "Site",
        "template": "Template",
        "content_hash": "Content hash",
        "results": "Results",
        "step": "Step",
        "value": "Value",
        "result": "Result",
        "correction": "Correction",
        "deviations": "Deviations",
        "description": "Description",
        "status": "Status",
        "justification": "Justification",
        "proposed_conclusion": "System-proposed conclusion",
        "conclusion": "Author-validated conclusion",
        "signatures": "Signatures",
        "meaning": "Meaning",
        "signer": "Signer",
        "signed_at": "Date and time",
        "record_hash": "Signed hash",
        "attachments": "Attachments and raw data",
        "filename": "File",
        "size": "Size",
    },
}


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


CONCLUSION_LABELS = {
    "incomplete": {
        "fr": "Conclusion indéterminée — résultats incomplets ou invalides",
        "en": "Undetermined conclusion — incomplete or invalid results",
    },
    "pending_deviation": {
        "fr": "Écart en attente d’approbation",
        "en": "Deviation pending approval",
    },
    "non_conformant_pending_deviation": {
        "fr": "Non conforme — écart en attente d’approbation",
        "en": "Non-conformant — deviation pending approval",
    },
    "non_conformant_with_approved_deviation": {
        "fr": "Non conforme avec écart approuvé",
        "en": "Non-conformant with approved deviation",
    },
    "non_conformant": {"fr": "Non conforme", "en": "Non-conformant"},
    "conformant_with_approved_deviation": {
        "fr": "Conforme avec écart approuvé",
        "en": "Conformant with approved deviation",
    },
    "conformant": {"fr": "Conforme", "en": "Conformant"},
}


def propose_conclusion(
    db: Session,
    protocol: Protocol,
    language: str,
    results: list[ProtocolResult] | None = None,
    deviations: list[Deviation] | None = None,
) -> dict[str, Any]:
    if results is None:
        results = list(
            db.scalars(
                select(ProtocolResult).where(ProtocolResult.protocol_id == protocol.id)
            ).all()
        )
    if deviations is None:
        deviations = list(
            db.scalars(select(Deviation).where(Deviation.protocol_id == protocol.id)).all()
        )
    latest: dict[str, ProtocolResult] = {}
    for result in results:
        current = latest.get(result.step_key)
        if current is None or result.version > current.version:
            latest[result.step_key] = result
    incomplete: list[str] = []
    non_conformant: list[str] = []
    for step in protocol.content.get("steps", []):
        key = step["key"]
        latest_result = latest.get(key)
        if (
            latest_result is None
            or not latest_result.is_complete
            or latest_result.acceptance_status == "error"
        ):
            incomplete.append(key)
        elif latest_result.acceptance_status == "non_conformant":
            non_conformant.append(key)
    open_deviations = [
        item for item in deviations if DeviationStatus(item.status) == DeviationStatus.OPEN
    ]
    approved_steps = {
        item.step_key
        for item in deviations
        if DeviationStatus(item.status) == DeviationStatus.APPROVED and item.step_key is not None
    }
    if incomplete:
        code = "incomplete"
    elif open_deviations:
        code = "non_conformant_pending_deviation" if non_conformant else "pending_deviation"
    elif non_conformant:
        code = (
            "non_conformant_with_approved_deviation"
            if all(key in approved_steps for key in non_conformant)
            else "non_conformant"
        )
    elif any(DeviationStatus(item.status) == DeviationStatus.APPROVED for item in deviations):
        code = "conformant_with_approved_deviation"
    else:
        code = "conformant"
    return {
        "code": code,
        "label": CONCLUSION_LABELS[code][language],
        "incomplete_steps": incomplete,
        "non_conformant_steps": non_conformant,
        "open_deviation_ids": [str(item.id) for item in open_deviations],
    }


def build_report_content(
    db: Session, protocol: Protocol, conclusion: str, language: str
) -> dict[str, Any]:
    results = list(
        db.scalars(
            select(ProtocolResult)
            .where(ProtocolResult.protocol_id == protocol.id)
            .order_by(ProtocolResult.step_key, ProtocolResult.version)
        ).all()
    )
    deviations = list(
        db.scalars(
            select(Deviation).where(Deviation.protocol_id == protocol.id).order_by(Deviation.created_at)
        ).all()
    )
    attachments = db.scalars(
        select(Attachment)
        .where(Attachment.protocol_id == protocol.id, Attachment.deleted_at.is_(None))
        .order_by(Attachment.created_at)
    ).all()
    protocol_data = protocol_payload(protocol)
    for volatile_field in (
        "status",
        "current_step",
        "suspension_reason",
        "time_review_required",
        "started_at",
        "closed_at",
    ):
        protocol_data.pop(volatile_field, None)
    return {
        "protocol": protocol_data,
        "asset": asset_payload(protocol.asset),
        "template": template_payload(protocol.template),
        "results": [result_payload(item) for item in results],
        "deviations": [deviation_payload(item) for item in deviations],
        "attachments": [
            {
                "original_name": item.original_name,
                "media_type": item.media_type,
                "size_bytes": item.size_bytes,
                "sha256": item.sha256,
            }
            for item in attachments
        ],
        "conclusion": conclusion,
        "proposed_conclusion": propose_conclusion(
            db, protocol, language, results=results, deviations=deviations
        ),
        "language": language,
    }


def report_content_hash(content: dict[str, Any], version: Any) -> str:
    if version == 1:
        return hash_value(content)
    if version != 2:
        raise HTTPException(status_code=409, detail="Unsupported report content hash version")
    stable = dict(content)
    protocol = dict(stable.get("protocol", {}))
    protocol.pop("version", None)
    stable["protocol"] = protocol
    return hash_value(stable)


def related_signatures(
    db: Session,
    protocol: Protocol,
    report: Report,
    include_global_audit: bool = False,
) -> list[Signature]:
    entities = build_related_entities(db, protocol, [report], include_global_audit)
    return load_related_signatures(db, entities)


def render_report(
    db: Session,
    report: Report,
    final: bool,
    include_global_audit: bool = False,
) -> tuple[Path, str, str | None]:
    protocol = db.get(Protocol, report.protocol_id)
    if protocol is None:
        raise HTTPException(status_code=404, detail="Protocol not found")
    settings = get_settings()
    directory = settings.storage_path / "reports" / str(report.id)
    directory.mkdir(parents=True, exist_ok=True)
    suffix = "final" if final else "draft"
    destination = directory / f"report-{suffix}.pdf"
    temporary = directory / f"report-{suffix}-{uuid4().hex}.tmp"
    content = report.manifest["content"]
    signatures = related_signatures(db, protocol, report, include_global_audit)
    language = report.language
    report_config = content["template"].get("content", {}).get("report", {})
    report_title = report_config.get("title", {}).get(language, LABELS[language]["title"])
    report_introduction = report_config.get("introduction", {}).get(language, "")
    html = (
        Environment(autoescape=True)
        .from_string(TEMPLATE)
        .render(
            content=content,
            report=report,
            signatures=signatures,
            labels=LABELS[language],
            language=language,
            report_title=report_title,
            report_introduction=report_introduction,
            now=utcnow().isoformat(),
        )
    )
    attachments: list[PdfAttachment] = []
    with ExitStack() as stack:
        for item in db.scalars(
            select(Attachment).where(
                Attachment.protocol_id == protocol.id, Attachment.deleted_at.is_(None)
            )
        ):
            path = Path(item.storage_uri)
            if file_sha256(path) != item.sha256:
                raise HTTPException(
                    status_code=409, detail=f"Attachment integrity failure: {item.original_name}"
                )
            source = stack.enter_context(path.open("rb"))
            attachments.append(
                PdfAttachment(
                    file_obj=source,
                    name=item.original_name,
                    description=f"QServe original — SHA-256 {item.sha256}",
                    relationship="Data",
                )
            )
        HTML(string=html, base_url=str(directory)).write_pdf(
            temporary,
            pdf_variant="pdf/a-3b",
            attachments=attachments,
            full_fonts=True,
            custom_metadata=True,
        )
    os.replace(temporary, destination)
    pdf_hash = file_sha256(destination)
    detached = get_signing_service().sign_bytes(destination.read_bytes()) if final else None
    return destination, pdf_hash, detached


def create_report(
    db: Session, protocol: Protocol, conclusion: str, language: str, context: AuthContext
) -> Report:
    protocol = lock_protocol(db, protocol.id)
    assert_required_attachments(db, protocol)
    content = build_report_content(db, protocol, conclusion, language)
    version = (
        db.scalar(
            select(Report.version)
            .where(Report.protocol_id == protocol.id)
            .order_by(Report.version.desc())
            .limit(1)
        )
        or 0
    )
    report = Report(
        protocol_id=protocol.id,
        version=version + 1,
        language=language,
        status="draft",
        pdf_path="",
        pdf_sha256="",
        manifest={
            "content_hash_version": 2,
            "content_hash": report_content_hash(content, 2),
            "content": content,
        },
        created_by=context.user.id,
    )
    db.add(report)
    db.flush()
    path, pdf_hash, _ = render_report(
        db,
        report,
        final=False,
        include_global_audit=user_has_permission(
            context.user, "audit.read", None, protocol.domain
        ),
    )
    report.pdf_path = str(path)
    report.pdf_sha256 = pdf_hash
    report.manifest["draft_pdf"] = {"path": str(path), "sha256": pdf_hash}
    db.flush()
    record_audit(
        db,
        "report.created",
        "report",
        report.id,
        context.user.id,
        new_value=report_payload(report),
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    return report


def approve_and_finalize_report(
    db: Session, report: Report, context: AuthContext, password: str, mfa_code: str | None = None
) -> Signature:
    from app.services.signatures import create_signature

    protocol = lock_protocol(db, report.protocol_id)
    locked_report = db.scalar(
        select(Report)
        .where(Report.id == report.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if locked_report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    if locked_report.status != "draft":
        raise HTTPException(status_code=409, detail="Only draft reports can be finalized")
    report = locked_report
    content = report.manifest["content"]
    hash_version = report.manifest.get("content_hash_version", 1)
    if report_content_hash(content, hash_version) != report.manifest["content_hash"]:
        raise HTTPException(status_code=409, detail="Report content hash is invalid")
    current = build_report_content(db, protocol, content["conclusion"], report.language)
    if report_content_hash(current, hash_version) != report.manifest["content_hash"]:
        raise HTTPException(status_code=409, detail="Report is stale; create a new version")
    signature = create_signature(
        db,
        "report",
        report.id,
        "approval",
        context,
        password,
        "password",
        context.request_id,
        mfa_code=mfa_code,
    )
    report.status = "finalizing"
    db.flush()
    path, pdf_hash, detached = render_report(
        db,
        report,
        final=True,
        include_global_audit=user_has_permission(
            context.user, "audit.read", None, protocol.domain
        ),
    )
    report.manifest["final_pdf"] = {
        "path": str(path),
        "sha256": pdf_hash,
        "detached_signature": detached,
    }
    report.pdf_path = str(path)
    report.pdf_sha256 = pdf_hash
    report.detached_signature = detached
    report.status = "approved"
    report.approved_by = context.user.id
    report.approved_at = utcnow()
    db.flush()
    record_audit(
        db,
        "report.finalized",
        "report",
        report.id,
        context.user.id,
        new_value=report_payload(report),
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    return signature


def report_payload(report: Report) -> dict[str, Any]:
    return {
        "id": str(report.id),
        "protocol_id": str(report.protocol_id),
        "version": report.version,
        "language": report.language,
        "status": report.status,
        "pdf_sha256": report.pdf_sha256,
        "manifest": {key: value for key, value in report.manifest.items() if key != "content"},
        "proposed_conclusion": report.manifest.get("content", {}).get("proposed_conclusion"),
        "created_by": str(report.created_by),
        "approved_by": str(report.approved_by) if report.approved_by else None,
        "approved_at": report.approved_at.isoformat() if report.approved_at else None,
        "created_at": report.created_at.isoformat(),
    }


def verify_report_pdf(db: Session, report: Report) -> dict[str, Any]:
    path = Path(report.pdf_path)
    exists = path.exists()
    pdf_hash = file_sha256(path) if exists else None
    hash_valid = pdf_hash == report.pdf_sha256
    detached_valid = False
    pdfa_valid = False
    attachment_names: list[str] = []
    if exists and hash_valid:
        detached_valid = get_signing_service().verify_bytes(
            path.read_bytes(), report.detached_signature or ""
        )
        reader = PdfReader(path)
        root = cast(DictionaryObject, reader.trailer["/Root"].get_object())
        metadata = root.get("/Metadata")
        xmp = metadata.get_object().get_data().decode("utf-8", errors="replace") if metadata else ""
        pdfa_valid = 'pdfaid:part="3"' in xmp and 'pdfaid:conformance="B"' in xmp
        attachment_names = list(reader.attachments)
    return {
        "exists": exists,
        "hash_valid": hash_valid,
        "detached_valid": detached_valid,
        "pdfa_3b_declared": pdfa_valid,
        "attachments": attachment_names,
        "valid": exists and hash_valid and detached_valid and pdfa_valid,
    }


def build_dossier(
    db: Session,
    report: Report,
    include_global_audit: bool = False,
) -> tempfile.SpooledTemporaryFile[bytes]:
    protocol = db.get(Protocol, report.protocol_id)
    if protocol is None:
        raise HTTPException(status_code=404, detail="Protocol not found")
    verification = verify_report_pdf(db, report)
    if not verification["valid"]:
        raise HTTPException(status_code=409, detail="Report verification failed")
    output = tempfile.SpooledTemporaryFile(max_size=50 * 1024 * 1024)
    manifest: dict[str, Any] = {
        "report": report_payload(report),
        "verification": verification,
        "files": {},
    }
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:

        def add_bytes(name: str, value: bytes) -> None:
            archive.writestr(name, value)
            manifest["files"][name] = hashlib.sha256(value).hexdigest()

        pdf_path = Path(report.pdf_path)
        add_bytes("report/report.pdf", pdf_path.read_bytes())
        add_bytes("report/report.pdf.sig", (report.detached_signature or "").encode())
        add_bytes("report/content.json", canonical_json(report.manifest["content"]))
        add_bytes("report/manifest.json", canonical_json(report.manifest))
        add_bytes(
            "security/public-key.json",
            canonical_json(
                {
                    "algorithm": "Ed25519",
                    "key_id": get_signing_service().key_id(),
                    "value": get_signing_service().public_key_base64(),
                }
            ),
        )
        entities = build_related_entities(db, protocol, [report], include_global_audit)
        signatures = load_related_signatures(db, entities)
        add_bytes(
            "signatures/signatures.json",
            canonical_json([signature_payload(item) for item in signatures]),
        )
        attachment_items = db.scalars(
            select(Attachment).where(
                Attachment.protocol_id == protocol.id, Attachment.deleted_at.is_(None)
            )
        ).all()
        events = load_related_audit_events(db, entities, signatures)
        add_bytes(
            "audit/audit.json",
            canonical_json(
                [
                    {
                        "id": item.id,
                        "occurred_at": item.occurred_at.isoformat(),
                        "action": item.action,
                        "entity_type": item.entity_type,
                        "entity_id": item.entity_id,
                        "old_value": item.old_value,
                        "new_value": item.new_value,
                        "reason": item.reason,
                        "hash": item.hash,
                        "previous_hash": item.previous_hash,
                    }
                    for item in events
                ]
            ),
        )
        csv_output = io.StringIO()
        writer = csv.writer(csv_output)
        writer.writerow(
            ["id", "occurred_at", "action", "entity_type", "entity_id", "reason", "hash"]
        )
        for item in events:
            writer.writerow(
                [
                    spreadsheet_cell(value)
                    for value in (
                        item.id,
                        item.occurred_at.isoformat(),
                        item.action,
                        item.entity_type,
                        item.entity_id,
                        item.reason,
                        item.hash,
                    )
                ]
            )
        add_bytes("audit/audit.csv", csv_output.getvalue().encode("utf-8-sig"))
        for attachment_item in attachment_items:
            path = Path(attachment_item.storage_uri)
            add_bytes(
                f"originals/{attachment_item.sha256}/{attachment_item.original_name}",
                path.read_bytes(),
            )
        add_bytes("manifest.json", canonical_json(manifest))
    output.seek(0)
    return output
