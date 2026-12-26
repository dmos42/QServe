from collections.abc import Sequence
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models import (
    Attachment,
    AuditEvent,
    Deviation,
    Protocol,
    ProtocolResult,
    Report,
    Signature,
    WorkflowTask,
)


@dataclass(frozen=True)
class RelatedEntity:
    entity_id: UUID
    signature_type: str | None
    audit_type: str | None


def build_related_entities(
    db: Session,
    protocol: Protocol,
    reports: Sequence[Report] = (),
    include_global_audit: bool = False,
) -> list[RelatedEntity]:
    entities = [RelatedEntity(protocol.id, "protocol", "protocol")]
    template = protocol.template
    template_allowed = template.site_id is not None or include_global_audit
    entities.append(
        RelatedEntity(
            template.id,
            "template" if template_allowed else None,
            "template" if template_allowed else None,
        )
    )
    workflow = protocol.workflow
    if workflow is not None:
        workflow_allowed = workflow.site_id is not None or include_global_audit
        entities.append(
            RelatedEntity(
                workflow.id,
                "workflow" if workflow_allowed else None,
                "workflow" if workflow_allowed else None,
            )
        )
    entities.extend(
        RelatedEntity(item, "result", "protocol_result")
        for item in db.scalars(
            select(ProtocolResult.id).where(ProtocolResult.protocol_id == protocol.id)
        )
    )
    entities.extend(
        RelatedEntity(item, "deviation", "deviation")
        for item in db.scalars(
            select(Deviation.id).where(Deviation.protocol_id == protocol.id)
        )
    )
    entities.extend(
        RelatedEntity(item, "task", "workflow_task")
        for item in db.scalars(
            select(WorkflowTask.id).where(WorkflowTask.protocol_id == protocol.id)
        )
    )
    entities.extend(RelatedEntity(report.id, "report", "report") for report in reports)
    entities.extend(
        RelatedEntity(item, None, "attachment")
        for item in db.scalars(
            select(Attachment.id).where(
                Attachment.protocol_id == protocol.id,
                Attachment.deleted_at.is_(None),
            )
        )
    )
    return entities


def load_related_signatures(
    db: Session, entities: Sequence[RelatedEntity]
) -> list[Signature]:
    conditions = [
        and_(
            Signature.entity_type == entity.signature_type,
            Signature.entity_id == str(entity.entity_id),
        )
        for entity in entities
        if entity.signature_type is not None
    ]
    if not conditions:
        return []
    return list(
        db.scalars(select(Signature).where(or_(*conditions)).order_by(Signature.signed_at))
    )


def load_related_audit_events(
    db: Session,
    entities: Sequence[RelatedEntity],
    signatures: Sequence[Signature],
) -> list[AuditEvent]:
    conditions = [
        and_(
            AuditEvent.entity_type == entity.audit_type,
            AuditEvent.entity_id == str(entity.entity_id),
        )
        for entity in entities
        if entity.audit_type is not None
    ]
    parents = {
        (entity.signature_type, str(entity.entity_id)): entity
        for entity in entities
        if entity.signature_type is not None
    }
    for signature in signatures:
        parent = parents.get((signature.entity_type, signature.entity_id))
        if parent is not None and parent.audit_type is not None:
            conditions.append(
                and_(
                    AuditEvent.entity_type == "signature",
                    AuditEvent.entity_id == str(signature.id),
                )
            )
    if not conditions:
        return []
    return list(db.scalars(select(AuditEvent).where(or_(*conditions)).order_by(AuditEvent.id)))
