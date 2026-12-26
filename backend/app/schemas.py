from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models import Asset, DocumentTemplate, Protocol, ProtocolStatus, User


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginRequest(InputModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=128)
    device_id: str = Field(min_length=8, max_length=120)
    mfa_code: str | None = Field(default=None, max_length=64)


class RefreshRequest(InputModel):
    refresh_token: str = Field(min_length=20, max_length=200)
    device_id: str = Field(min_length=8, max_length=120)


class UserCreate(InputModel):
    username: str = Field(min_length=3, max_length=120, pattern=r"^[a-zA-Z0-9_.@-]+$")
    email: EmailStr | None = None
    display_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=12, max_length=128)
    language: str = Field(default="fr", pattern="^(fr|en)$")
    is_external: bool = False
    expires_at: datetime | None = None


class RoleCreate(InputModel):
    name: str = Field(min_length=2, max_length=80)
    permissions: list[str] = Field(min_length=1, max_length=100)


class UserRoleCreate(InputModel):
    user_id: UUID
    role_id: UUID
    site_id: UUID | None = None
    domain: str | None = Field(default=None, max_length=80)
    expires_at: datetime | None = None


class SiteCreate(InputModel):
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)


class AssetPolicy(InputModel):
    alert_thresholds: list[int] | None = Field(default=None, min_length=1, max_length=8)

    @field_validator("alert_thresholds")
    @classmethod
    def validate_alert_thresholds(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if any(day < 1 or day > 3650 for day in value):
            raise ValueError("Alert thresholds must be between 1 and 3650 days")
        if len(value) != len(set(value)):
            raise ValueError("Alert thresholds must be unique")
        return sorted(value, reverse=True)


class AssetCreate(AssetPolicy):
    site_id: UUID
    parent_id: UUID | None = None
    asset_type: str = Field(min_length=1, max_length=50)
    code: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=250)
    domain: str = Field(min_length=1, max_length=80)
    qualification_due_at: datetime | None = None
    calibration_valid_until: datetime | None = None
    requalification_months: int | None = Field(default=None, ge=1, le=120)
    risk_class: str | None = Field(default=None, pattern="^(low|medium|high|critical)$")
    attributes: dict[str, Any] = Field(default_factory=dict)


class AssetUpdate(AssetPolicy):
    version: int = Field(ge=1)
    name: str | None = Field(default=None, min_length=1, max_length=250)
    parent_id: UUID | None = None
    qualification_due_at: datetime | None = None
    calibration_valid_until: datetime | None = None
    requalification_months: int | None = Field(default=None, ge=1, le=120)
    risk_class: str | None = Field(default=None, pattern="^(low|medium|high|critical)$")
    attributes: dict[str, Any] | None = None
    change_reason: str = Field(min_length=3, max_length=1000)


class TemplateCreate(InputModel):
    code: str = Field(min_length=1, max_length=100)
    domain: str = Field(min_length=1, max_length=80)
    site_id: UUID | None = None
    content: dict[str, Any]


class TemplateStatusChange(InputModel):
    target: str = Field(pattern="^(in_review|approved|effective|retired|draft)$")
    reason: str | None = Field(default=None, max_length=1000)
    password: str | None = Field(default=None, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=64)


class ProtocolCreate(InputModel):
    template_id: UUID
    asset_id: UUID
    workflow_id: UUID | None = None
    code: str | None = Field(default=None, max_length=120)
    requalification_months: int | None = Field(default=None, ge=1, le=120)


class ProtocolStatusChange(InputModel):
    target: ProtocolStatus
    reason: str | None = Field(default=None, max_length=2000)
    password: str | None = Field(default=None, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=64)


class ResultInput(InputModel):
    step_key: str = Field(min_length=1, max_length=100)
    value: Any = None
    base_version: int = Field(default=0, ge=0)
    device_id: str | None = Field(default=None, max_length=120)
    device_time: datetime | None = None
    correction_reason: str | None = Field(default=None, max_length=2000)
    is_complete: bool = True


class DeviationCreate(InputModel):
    protocol_id: UUID
    step_key: str | None = Field(default=None, max_length=100)
    description: str = Field(min_length=3, max_length=5000)
    impact: dict[str, Any] = Field(default_factory=dict)
    justification: str = Field(min_length=3, max_length=5000)
    external_reference: str | None = Field(default=None, max_length=120)
    due_at: datetime | None = None
    device_id: str | None = Field(default=None, max_length=120)
    device_time: datetime | None = None


class DeviationReview(InputModel):
    target: str = Field(pattern="^(approved|rejected)$")
    reason: str = Field(min_length=3, max_length=2000)
    password: str = Field(min_length=1, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=64)


class SignatureCreate(InputModel):
    entity_type: str = Field(pattern="^(template|protocol|deviation|report|result|workflow|task)$")
    entity_id: UUID
    meaning: str = Field(min_length=2, max_length=60)
    password: str = Field(min_length=1, max_length=128)
    reauth_method: str = Field(default="password", pattern="^(password|password_mfa)$")
    mfa_code: str | None = Field(default=None, max_length=64)


class MfaEnroll(InputModel):
    password: str = Field(min_length=1, max_length=128)


class MfaEnable(InputModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=64)


class MfaDisable(InputModel):
    password: str = Field(min_length=1, max_length=128)
    code: str = Field(min_length=6, max_length=64)


class SyncEventInput(InputModel):
    id: UUID
    entity_type: str = Field(pattern="^(result|deviation|protocol)$")
    entity_id: str = Field(min_length=1, max_length=120)
    base_version: int = Field(ge=0, le=1000000)
    payload: dict[str, Any]
    device_time: str
    previous_client_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    client_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("device_time")
    @classmethod
    def normalize_device_time(cls, value: str) -> str:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError("Invalid device time") from exc
        if parsed.tzinfo is None:
            raise ValueError("Device time must include a timezone")
        return parsed.astimezone(UTC).isoformat()


class SyncRequest(InputModel):
    idempotency_key: str = Field(min_length=8, max_length=120)
    device_id: str = Field(min_length=8, max_length=120)
    events: list[SyncEventInput] = Field(min_length=1, max_length=100)


class WorkflowCreate(InputModel):
    code: str = Field(min_length=1, max_length=100)
    domain: str = Field(min_length=1, max_length=80)
    site_id: UUID | None = None
    definition: dict[str, Any]


class WorkflowStatusChange(InputModel):
    target: str = Field(pattern="^(draft|in_review|approved|effective|retired)$")
    reason: str | None = Field(default=None, max_length=1000)
    password: str | None = Field(default=None, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=64)


class TaskComplete(InputModel):
    reason: str | None = Field(default=None, max_length=2000)
    password: str | None = Field(default=None, max_length=128)
    mfa_code: str | None = Field(default=None, max_length=64)


class TaskDelegate(InputModel):
    assignee_id: UUID
    reason: str = Field(min_length=3, max_length=2000)


class ReportCreate(InputModel):
    language: str = Field(default="fr", pattern="^(fr|en)$")
    conclusion: str = Field(min_length=3, max_length=5000)


class ImportRequest(InputModel):
    kind: str = Field(pattern="^(assets|documents)$")
    mapping: dict[str, Any] = Field(default_factory=dict)
    dry_run: bool = True


class ImportLink(InputModel):
    protocol_id: UUID


def enum_value(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def role_payload(assignment: Any) -> dict[str, Any]:
    return {
        "role": assignment.role.name,
        "permissions": assignment.role.permissions,
        "site_id": str(assignment.site_id) if assignment.site_id else None,
        "domain": assignment.domain,
        "expires_at": assignment.expires_at.isoformat() if assignment.expires_at else None,
    }


def user_payload(user: User) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "username": user.username,
        "email": user.email,
        "mfa_enabled": user.mfa_enabled,
        "display_name": user.display_name,
        "language": user.language,
        "is_external": user.is_external,
        "expires_at": user.expires_at.isoformat() if user.expires_at else None,
        "roles": [role_payload(assignment) for assignment in user.roles],
    }


def asset_payload(asset: Asset) -> dict[str, Any]:
    return {
        "id": str(asset.id),
        "site_id": str(asset.site_id),
        "parent_id": str(asset.parent_id) if asset.parent_id else None,
        "asset_type": asset.asset_type,
        "code": asset.code,
        "name": asset.name,
        "domain": asset.domain,
        "qualification_status": enum_value(asset.qualification_status),
        "qualification_due_at": asset.qualification_due_at.isoformat()
        if asset.qualification_due_at
        else None,
        "calibration_valid_until": asset.calibration_valid_until.isoformat()
        if asset.calibration_valid_until
        else None,
        "requalification_months": asset.requalification_months,
        "risk_class": asset.risk_class,
        "alert_thresholds": asset.alert_thresholds,
        "attributes": asset.attributes,
        "version": asset.version,
        "deleted_at": asset.deleted_at.isoformat() if asset.deleted_at else None,
    }


def template_payload(template: DocumentTemplate) -> dict[str, Any]:
    return {
        "id": str(template.id),
        "code": template.code,
        "version": template.version,
        "domain": template.domain,
        "site_id": str(template.site_id) if template.site_id else None,
        "status": enum_value(template.status),
        "content": template.content,
        "content_hash": template.content_hash,
        "created_by": str(template.created_by),
        "effective_at": template.effective_at.isoformat() if template.effective_at else None,
        "retired_at": template.retired_at.isoformat() if template.retired_at else None,
    }


def protocol_payload(protocol: Protocol) -> dict[str, Any]:
    return {
        "id": str(protocol.id),
        "code": protocol.code,
        "template_id": str(protocol.template_id),
        "template_version": protocol.template_version,
        "workflow_id": str(protocol.workflow_id) if protocol.workflow_id else None,
        "workflow_snapshot": protocol.workflow_snapshot,
        "workflow_hash": protocol.workflow_hash,
        "asset_id": str(protocol.asset_id),
        "site_id": str(protocol.site_id),
        "domain": protocol.domain,
        "status": enum_value(protocol.status),
        "version": protocol.version,
        "content": protocol.content,
        "prefill_values": protocol.prefill_values,
        "content_hash": protocol.content_hash,
        "created_by": str(protocol.created_by),
        "current_step": protocol.current_step,
        "suspension_reason": protocol.suspension_reason,
        "time_review_required": protocol.time_review_required,
        "requalification_months": protocol.requalification_months,
        "started_at": protocol.started_at.isoformat() if protocol.started_at else None,
        "closed_at": protocol.closed_at.isoformat() if protocol.closed_at else None,
    }
