from calendar import monthrange
from datetime import datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.dependencies import AuthContext, authorize
from app.models import Protocol


def can(context: AuthContext, permission: str, site_id: UUID | None, domain: str | None) -> bool:
    try:
        authorize(context, permission, site_id, domain)
        return True
    except HTTPException as exc:
        if exc.status_code == 403:
            return False
        raise


def get_protocol(db: Session, protocol_id: UUID) -> Protocol:
    protocol = db.get(Protocol, protocol_id)
    if protocol is None:
        raise HTTPException(status_code=404, detail="Protocol not found")
    return protocol


def add_months(value: datetime, months: int) -> datetime:
    month_index = value.month - 1 + months
    year = value.year + month_index // 12
    month = month_index % 12 + 1
    day = min(value.day, monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)
