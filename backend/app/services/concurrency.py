from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Protocol, WorkflowTask


def lock_protocol(db: Session, protocol_id: UUID) -> Protocol:
    protocol = db.scalar(
        select(Protocol)
        .where(Protocol.id == protocol_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if protocol is None:
        raise HTTPException(status_code=404, detail="Protocol not found")
    return protocol


def lock_workflow_task(db: Session, task_id: UUID) -> WorkflowTask:
    task = db.scalar(
        select(WorkflowTask)
        .where(WorkflowTask.id == task_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if task is None:
        raise HTTPException(status_code=404, detail="Workflow task not found")
    return task
