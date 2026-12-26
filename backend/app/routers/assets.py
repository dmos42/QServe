import io
from typing import Any
from uuid import UUID

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.db import get_db
from app.dependencies import AuthContext, authorize, authorize_site, get_auth_context
from app.models import Asset, Site, alert_thresholds, utcnow
from app.schemas import AssetCreate, AssetUpdate, SiteCreate, asset_payload
from app.services.scopes import accessible_site_scope, permission_scope, requested_scope

router = APIRouter(prefix="/api", tags=["assets"])


def validate_parent(
    db: Session,
    site_id: UUID,
    parent_id: UUID,
    asset_id: UUID | None = None,
) -> None:
    seen: set[UUID] = set()
    current_id: UUID | None = parent_id
    while current_id is not None:
        if current_id == asset_id or current_id in seen:
            raise HTTPException(status_code=422, detail="Invalid parent asset")
        seen.add(current_id)
        parent = db.get(Asset, current_id)
        if parent is None or parent.site_id != site_id or parent.deleted_at is not None:
            raise HTTPException(status_code=422, detail="Invalid parent asset")
        current_id = parent.parent_id


@router.get("/sites")
def list_sites(
    db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> list[dict[str, Any]]:
    sites = db.scalars(
        select(Site)
        .where(Site.active.is_(True), accessible_site_scope(context, Site.id))
        .order_by(Site.name)
    ).all()
    return [{"id": str(site.id), "code": site.code, "name": site.name} for site in sites]


@router.post("/sites", status_code=201)
def create_site(
    payload: SiteCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "site.admin")
    site = Site(code=payload.code.upper(), name=payload.name)
    db.add(site)
    db.flush()
    record_audit(
        db,
        "site.created",
        "site",
        site.id,
        context.user.id,
        new_value={"code": site.code, "name": site.name},
        request_id=context.request_id,
    )
    db.commit()
    return {"id": str(site.id), "code": site.code, "name": site.name}


@router.get("/assets")
def list_assets(
    site_id: UUID,
    domain: str | None = None,
    asset_type: str | None = None,
    parent_id: UUID | None = None,
    search: str | None = Query(default=None, max_length=200),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    if domain is None:
        authorize_site(context, "asset.read", site_id)
    else:
        authorize(context, "asset.read", site_id, domain)
    statement = select(Asset).where(
        Asset.deleted_at.is_(None),
        permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
        *requested_scope(site_id, domain, Asset.site_id, Asset.domain),
    )
    if asset_type:
        statement = statement.where(Asset.asset_type == asset_type)
    if parent_id:
        statement = statement.where(Asset.parent_id == parent_id)
    if search:
        pattern = f"%{search}%"
        statement = statement.where(Asset.name.ilike(pattern) | Asset.code.ilike(pattern))
    assets = db.scalars(
        statement.order_by(Asset.code, Asset.id).offset(offset).limit(limit)
    ).all()
    return [asset_payload(asset) for asset in assets]


@router.post("/assets", status_code=201)
def create_asset(
    payload: AssetCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "asset.create", payload.site_id, payload.domain)
    site = db.get(Site, payload.site_id)
    if site is None or not site.active:
        raise HTTPException(status_code=422, detail="Invalid site")
    if payload.parent_id is not None:
        validate_parent(db, payload.site_id, payload.parent_id)
    asset = Asset(
        site_id=payload.site_id,
        parent_id=payload.parent_id,
        asset_type=payload.asset_type,
        code=payload.code.upper(),
        name=payload.name,
        domain=payload.domain,
        qualification_due_at=payload.qualification_due_at,
        calibration_valid_until=payload.calibration_valid_until,
        requalification_months=payload.requalification_months,
        risk_class=payload.risk_class,
        alert_thresholds=alert_thresholds(payload.alert_thresholds),
        attributes=payload.attributes,
        created_by=context.user.id,
    )
    db.add(asset)
    db.flush()
    record_audit(
        db,
        "asset.created",
        "asset",
        asset.id,
        context.user.id,
        new_value=asset_payload(asset),
        request_id=context.request_id,
        site_id=asset.site_id,
        domain=asset.domain,
    )
    db.commit()
    return asset_payload(asset)


@router.get("/assets/{asset_id}")
def get_asset(
    asset_id: UUID, db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> dict[str, Any]:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Asset not found")
    authorize(context, "asset.read", asset.site_id, asset.domain)
    result = asset_payload(asset)
    result["children"] = [
        asset_payload(child)
        for child in db.scalars(
            select(Asset)
            .where(
                Asset.parent_id == asset.id,
                Asset.deleted_at.is_(None),
                permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
            )
            .order_by(Asset.code)
        )
    ]
    return result


@router.put("/assets/{asset_id}")
def update_asset(
    asset_id: UUID,
    payload: AssetUpdate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Asset not found")
    authorize(context, "asset.update", asset.site_id, asset.domain)
    if payload.version != asset.version:
        raise HTTPException(status_code=409, detail="Asset version conflict")
    before = asset_payload(asset)
    if payload.name is not None:
        asset.name = payload.name
    if "parent_id" in payload.model_fields_set:
        if payload.parent_id is None:
            asset.parent_id = None
        else:
            validate_parent(db, asset.site_id, payload.parent_id, asset.id)
            asset.parent_id = payload.parent_id
    if "qualification_due_at" in payload.model_fields_set:
        asset.qualification_due_at = payload.qualification_due_at
    if "calibration_valid_until" in payload.model_fields_set:
        asset.calibration_valid_until = payload.calibration_valid_until
    if "requalification_months" in payload.model_fields_set:
        asset.requalification_months = payload.requalification_months
    if "risk_class" in payload.model_fields_set:
        asset.risk_class = payload.risk_class
    if "alert_thresholds" in payload.model_fields_set:
        asset.alert_thresholds = alert_thresholds(payload.alert_thresholds)
    if payload.attributes is not None:
        asset.attributes = payload.attributes
    asset.version += 1
    db.flush()
    record_audit(
        db,
        "asset.updated",
        "asset",
        asset.id,
        context.user.id,
        old_value=before,
        new_value=asset_payload(asset),
        reason=payload.change_reason,
        request_id=context.request_id,
        site_id=asset.site_id,
        domain=asset.domain,
    )
    db.commit()
    return asset_payload(asset)


@router.post("/assets/{asset_id}/logical-delete")
def logical_delete_asset(
    asset_id: UUID,
    reason: str = Query(min_length=3, max_length=1000),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Asset not found")
    authorize(context, "quality.asset.delete", asset.site_id, asset.domain)
    before = asset_payload(asset)
    asset.deleted_at = utcnow()
    asset.version += 1
    db.flush()
    record_audit(
        db,
        "asset.logically_deleted",
        "asset",
        asset.id,
        context.user.id,
        old_value=before,
        new_value=asset_payload(asset),
        reason=reason,
        request_id=context.request_id,
        site_id=asset.site_id,
        domain=asset.domain,
    )
    db.commit()
    return asset_payload(asset)


@router.get("/assets/{asset_id}/qr")
def asset_qr(
    asset_id: UUID, db: Session = Depends(get_db), context: AuthContext = Depends(get_auth_context)
) -> Response:
    asset = db.get(Asset, asset_id)
    if asset is None or asset.deleted_at is not None:
        raise HTTPException(status_code=404, detail="Asset not found")
    authorize(context, "asset.read", asset.site_id, asset.domain)
    image = qrcode.make(f"QSERVE:ASSET:{asset.id}:{asset.code}")
    buffer = io.BytesIO()
    image.save(buffer)
    return Response(
        content=buffer.getvalue(),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )
