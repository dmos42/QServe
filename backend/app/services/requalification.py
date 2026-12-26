from collections.abc import Iterator, Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.dependencies import AuthContext, authorize, authorize_any
from app.models import DEFAULT_ALERT_THRESHOLDS, Asset, utcnow
from app.security import as_utc
from app.services.notifications import notify_requalification_batch
from app.services.scopes import permission_scope, requested_scope

DUE_COLUMNS = {
    "requalification": Asset.qualification_due_at,
    "calibration": Asset.calibration_valid_until,
}


def iter_due_assets(
    db: Session,
    context: AuthContext,
    site_id: UUID | None,
    domain: str | None,
    days: int | None,
    kinds: Sequence[str] = ("requalification", "calibration"),
    page_size: int = 500,
) -> Iterator[tuple[Asset, str, datetime]]:
    now = utcnow()
    warning = now + timedelta(days=days) if days is not None else None
    for kind in kinds:
        column: Any = DUE_COLUMNS[kind]
        cursor: tuple[datetime, str, UUID] | None = None
        while True:
            filters = [
                Asset.deleted_at.is_(None),
                permission_scope(context, "asset.read", Asset.site_id, Asset.domain),
                *requested_scope(site_id, domain, Asset.site_id, Asset.domain),
                column.is_not(None),
            ]
            if warning is not None:
                filters.append(column <= warning)
            statement = select(Asset).where(*filters).order_by(column, Asset.code, Asset.id)
            if cursor is not None:
                statement = statement.where(
                    or_(
                        column > cursor[0],
                        and_(column == cursor[0], Asset.code > cursor[1]),
                        and_(
                            column == cursor[0],
                            Asset.code == cursor[1],
                            Asset.id > cursor[2],
                        ),
                    )
                )
            page = db.scalars(statement.limit(page_size)).all()
            for asset in page:
                due = getattr(asset, column.key)
                yield asset, kind, due
            if len(page) < page_size:
                break
            last = page[-1]
            cursor = (getattr(last, column.key), last.code, last.id)


def current_alert_threshold(
    thresholds: list[int] | None,
    due_at: datetime,
    now: datetime,
    maximum_days: int | None = None,
) -> int | None:
    remaining_days = (as_utc(due_at) - as_utc(now)).total_seconds() / 86400
    configured = thresholds or list(DEFAULT_ALERT_THRESHOLDS)
    eligible = [day for day in [*configured, 0] if remaining_days <= day]
    if not eligible:
        return None
    threshold = min(eligible)
    if maximum_days is not None and threshold > maximum_days:
        return None
    return threshold


def evaluate_alerts(
    db: Session,
    context: AuthContext,
    site_id: UUID | None = None,
    domain: str | None = None,
    days: int | None = None,
) -> dict[str, Any]:
    authorize_any(context, "notification.create")
    if site_id is not None:
        authorize(context, "notification.create", site_id, domain)
    now = utcnow()
    counts = {"requalification": 0, "calibration": 0}
    stages: dict[str, int] = {}

    def entries() -> Iterator[tuple[Asset, str, datetime, int]]:
        for asset, kind, due in iter_due_assets(db, context, site_id, domain, days):
            threshold = current_alert_threshold(asset.alert_thresholds, due, now, days)
            if threshold is None:
                continue
            counts[kind] += 1
            stage = "OVERDUE" if threshold == 0 else f"J{threshold}"
            key = f"{kind}:{stage}"
            stages[key] = stages.get(key, 0) + 1
            yield asset, kind, due, threshold

    created = len(notify_requalification_batch(db, entries()))
    result = {
        **counts,
        "notifications_created": created,
        "stages": dict(sorted(stages.items())),
    }
    record_audit(
        db,
        "requalification.evaluated",
        "asset",
        "all",
        context.user.id,
        new_value=result,
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()
    return result
