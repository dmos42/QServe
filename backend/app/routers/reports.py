from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, authorize, get_auth_context, user_has_permission
from app.models import ProtocolStatus, Report
from app.routers.common import get_protocol
from app.schemas import ReportCreate
from app.services.reports import (
    build_dossier,
    create_report,
    propose_conclusion,
    report_payload,
    verify_report_pdf,
)
from app.services.workflow import change_status

router = APIRouter(prefix="/api/reports", tags=["reports"])


@router.get("/protocols/{protocol_id}")
def list_protocol_reports(
    protocol_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "report.read", protocol.site_id, protocol.domain)
    reports = db.scalars(
        select(Report).where(Report.protocol_id == protocol.id).order_by(Report.version.desc())
    ).all()
    return [report_payload(report) for report in reports]


@router.get("/protocols/{protocol_id}/conclusion")
def get_conclusion_proposal(
    protocol_id: UUID,
    language: str = Query(default="fr", pattern="^(fr|en)$"),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "report.read", protocol.site_id, protocol.domain)
    return propose_conclusion(db, protocol, language)


@router.post("/protocols/{protocol_id}", status_code=201)
def create_protocol_report(
    protocol_id: UUID,
    payload: ReportCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    protocol = get_protocol(db, protocol_id)
    authorize(context, "report.submit", protocol.site_id, protocol.domain)
    if ProtocolStatus(protocol.status) != ProtocolStatus.REPORT_DRAFT:
        raise HTTPException(status_code=409, detail="Protocol is not ready for report creation")
    report = create_report(db, protocol, payload.conclusion, payload.language, context)
    change_status(db, protocol, ProtocolStatus.REPORT_REVIEW, context)
    db.commit()
    return report_payload(report)


@router.get("/{report_id}")
def get_report(
    report_id: UUID, db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> dict[str, Any]:
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    protocol = get_protocol(db, report.protocol_id)
    authorize(context, "report.read", protocol.site_id, protocol.domain)
    result = report_payload(report)
    result["verification"] = verify_report_pdf(db, report)
    return result


@router.get("/{report_id}/pdf")
def download_report(
    report_id: UUID, db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> FileResponse:
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    protocol = get_protocol(db, report.protocol_id)
    authorize(context, "report.read", protocol.site_id, protocol.domain)
    verification = verify_report_pdf(db, report)
    if not verification["valid"]:
        raise HTTPException(status_code=409, detail="Report verification failed")
    record_audit(
        db,
        "report.consulted",
        "report",
        report.id,
        context.user.id,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return FileResponse(
        report.pdf_path, media_type="application/pdf", filename=f"qserve-report-{report.id}.pdf"
    )


@router.get("/{report_id}/dossier")
def download_dossier(
    report_id: UUID, db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> StreamingResponse:
    report = db.get(Report, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    protocol = get_protocol(db, report.protocol_id)
    authorize(context, "inspection.read", protocol.site_id, protocol.domain)
    output = build_dossier(
        db,
        report,
        user_has_permission(context.user, "audit.read", None, protocol.domain),
    )
    record_audit(
        db,
        "inspection.dossier_exported",
        "report",
        report.id,
        context.user.id,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
        details={"user": context.user.username},
    )
    db.commit()
    return StreamingResponse(
        iter(lambda: output.read(1024 * 1024), b""),
        media_type="application/zip",
        headers={"Content-Disposition": f"attachment; filename=qserve-dossier-{report.id}.zip"},
        background=BackgroundTask(output.close),
    )
