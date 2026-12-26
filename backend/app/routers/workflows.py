from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit import record_audit
from app.canonical import hash_value
from app.db import get_db
from app.dependencies import (
    AuthContext,
    authorize,
    authorize_any,
    get_auth_context,
    user_has_permission,
)
from app.models import Protocol, User, WorkflowDefinition, WorkflowTask, utcnow
from app.routers.common import can, get_protocol
from app.schemas import TaskComplete, TaskDelegate, WorkflowCreate, WorkflowStatusChange
from app.security import user_can_authenticate
from app.services.concurrency import lock_workflow_task
from app.services.notifications import create_notification_entry
from app.services.rate_limit import authenticated_rate_limit
from app.services.scopes import permission_scope, requested_scope
from app.services.signatures import create_signature, signature_payload
from app.services.workflow_tasks import (
    assert_task_actionable,
    task_payload,
    task_protocol,
    validate_workflow_definition,
    workflow_payload,
)

router = APIRouter(prefix="/api", tags=["workflows"])
WORKFLOW_TRANSITIONS = {
    "draft": {"in_review"},
    "in_review": {"approved", "draft"},
    "approved": {"effective"},
    "effective": {"retired"},
    "retired": set(),
}
WORKFLOW_PERMISSIONS = {
    "in_review": "workflow.review.submit",
    "approved": "quality.workflow.approve",
    "effective": "quality.workflow.effective",
    "retired": "quality.workflow.retire",
    "draft": "workflow.review.return",
}


@router.get("/workflows")
def list_workflows(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=500, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    authorize_any(context, "workflow.read")
    statement = select(WorkflowDefinition).where(
        permission_scope(
            context,
            "workflow.read",
            WorkflowDefinition.site_id,
            WorkflowDefinition.domain,
            allow_shared_global=True,
        )
    )
    if site_id is not None:
        statement = statement.where(
            (WorkflowDefinition.site_id == site_id) | WorkflowDefinition.site_id.is_(None)
        )
    if domain is not None:
        statement = statement.where(WorkflowDefinition.domain == domain)
    statement = statement.order_by(
        WorkflowDefinition.code, WorkflowDefinition.version.desc(), WorkflowDefinition.id
    ).offset(offset).limit(limit)
    return [workflow_payload(item) for item in db.scalars(statement)]


@router.post("/workflows", status_code=201)
def create_workflow(
    payload: WorkflowCreate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize(context, "workflow.create", payload.site_id, payload.domain)
    try:
        definition = validate_workflow_definition(payload.definition)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    code = payload.code.upper()
    previous_versions = db.scalars(
        select(WorkflowDefinition.version).where(
            WorkflowDefinition.code == code,
            WorkflowDefinition.domain == payload.domain,
            WorkflowDefinition.site_id == payload.site_id,
        )
    ).all()
    workflow = WorkflowDefinition(
        code=code,
        version=max(previous_versions, default=0) + 1,
        domain=payload.domain,
        site_id=payload.site_id,
        definition=definition,
        content_hash=hash_value(definition),
        created_by=context.user.id,
    )
    db.add(workflow)
    db.flush()
    record_audit(
        db,
        "workflow.created",
        "workflow",
        workflow.id,
        context.user.id,
        new_value=workflow_payload(workflow),
        request_id=context.request_id,
        site_id=workflow.site_id,
        domain=workflow.domain,
    )
    db.commit()
    return workflow_payload(workflow)


@router.get("/workflows/{workflow_id}")
def get_workflow(
    workflow_id: UUID,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    workflow = db.get(WorkflowDefinition, workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    authorize(
        context,
        "workflow.read",
        workflow.site_id,
        workflow.domain,
        allow_shared_global=True,
    )
    return workflow_payload(workflow)


@router.post("/workflows/{workflow_id}/status")
def change_workflow_status(
    workflow_id: UUID,
    payload: WorkflowStatusChange,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    workflow = db.get(WorkflowDefinition, workflow_id)
    if workflow is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    current = workflow.status
    target = payload.target
    if target not in WORKFLOW_TRANSITIONS.get(current, set()):
        raise HTTPException(status_code=409, detail="Invalid workflow transition")
    authorize(context, WORKFLOW_PERMISSIONS[target], workflow.site_id, workflow.domain)
    if target in {"approved", "effective", "retired"} and not payload.password:
        raise HTTPException(status_code=422, detail="Re-authentication is required")
    if target in {"draft", "retired"} and not payload.reason:
        raise HTTPException(status_code=422, detail="A reason is required")
    before = workflow_payload(workflow)
    workflow.status = target
    if target == "effective":
        workflow.effective_at = utcnow()
        for previous in db.scalars(
            select(WorkflowDefinition).where(
                WorkflowDefinition.code == workflow.code,
                WorkflowDefinition.domain == workflow.domain,
                WorkflowDefinition.site_id == workflow.site_id,
                WorkflowDefinition.id != workflow.id,
                WorkflowDefinition.status == "effective",
            )
        ):
            previous_before = workflow_payload(previous)
            previous.status = "retired"
            previous.retired_at = utcnow()
            record_audit(
                db,
                "workflow.superseded",
                "workflow",
                previous.id,
                context.user.id,
                old_value=previous_before,
                new_value=workflow_payload(previous),
                reason="Superseded by new effective version",
                request_id=context.request_id,
                site_id=previous.site_id,
                domain=previous.domain,
            )
    if target == "retired":
        workflow.retired_at = utcnow()
    db.flush()
    signature = None
    if target in {"approved", "effective", "retired"}:
        meaning = {"approved": "approval", "effective": "effective", "retired": "retirement"}[
            target
        ]
        signature = create_signature(
            db,
            "workflow",
            workflow.id,
            meaning,
            context,
            payload.password or "",
            "password",
            context.request_id,
            mfa_code=payload.mfa_code,
        )
    record_audit(
        db,
        "workflow.status_changed",
        "workflow",
        workflow.id,
        context.user.id,
        old_value=before,
        new_value=workflow_payload(workflow),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=workflow.site_id,
        domain=workflow.domain,
    )
    db.commit()
    result = workflow_payload(workflow)
    result["signature"] = signature_payload(signature) if signature else None
    return result


@router.get("/tasks")
def list_tasks(
    protocol_id: UUID | None = None,
    include_completed: bool = False,
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> list[dict[str, Any]]:
    if protocol_id is not None:
        protocol = get_protocol(db, protocol_id)
        authorize(context, "protocol.read", protocol.site_id, protocol.domain)
        tasks = db.scalars(
            select(WorkflowTask)
            .where(WorkflowTask.protocol_id == protocol.id)
            .order_by(WorkflowTask.stage, WorkflowTask.position, WorkflowTask.created_at)
        ).all()
        return [
            {**task_payload(task), "protocol_code": protocol.code}
            for task in tasks
        ]
    authorize_any(context, "task.complete")
    filters = [
        WorkflowTask.assignee_id == context.user.id,
        permission_scope(context, "task.complete", Protocol.site_id, Protocol.domain),
    ]
    if not include_completed:
        filters.append(WorkflowTask.status == "pending")
    rows = db.execute(
        select(WorkflowTask, Protocol.code)
        .join(Protocol, WorkflowTask.protocol_id == Protocol.id)
        .where(*filters)
        .order_by(
            WorkflowTask.due_at.is_(None),
            WorkflowTask.due_at,
            WorkflowTask.created_at,
            WorkflowTask.id,
        )
        .offset(offset)
        .limit(limit)
    ).all()
    return [
        {**task_payload(task), "protocol_code": protocol_code}
        for task, protocol_code in rows
    ]


@router.post("/tasks/reminders/evaluate")
def evaluate_task_reminders(
    site_id: UUID | None = None,
    domain: str | None = Query(default=None, max_length=80),
    days: int = Query(default=0, ge=0, le=365),
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
) -> dict[str, Any]:
    authorize_any(context, "notification.create")
    if site_id is not None:
        authorize(context, "notification.create", site_id, domain)
    now = utcnow()
    filters = [
        WorkflowTask.status == "pending",
        WorkflowTask.due_at.is_not(None),
        WorkflowTask.due_at <= now + timedelta(days=days),
        permission_scope(context, "notification.create", Protocol.site_id, Protocol.domain),
        *requested_scope(site_id, domain, Protocol.site_id, Protocol.domain),
    ]
    created = 0
    candidates = 0
    offset = 0
    while True:
        rows = db.execute(
            select(WorkflowTask, Protocol)
            .join(Protocol, WorkflowTask.protocol_id == Protocol.id)
            .where(*filters)
            .order_by(WorkflowTask.due_at, WorkflowTask.id)
            .offset(offset)
            .limit(500)
        ).all()
        candidates += len(rows)
        for task, protocol in rows:
            assignee = task.assignee
            if not user_can_authenticate(assignee) or not user_has_permission(
                assignee, "task.complete", protocol.site_id, protocol.domain
            ):
                continue
            due = task.due_at.isoformat() if task.due_at else "—"
            _, inserted = create_notification_entry(
                db,
                assignee,
                "workflow.task.reminder",
                {"fr": "Rappel de tâche de workflow", "en": "Workflow task reminder"},
                {
                    "fr": f"{protocol.code} — {task.step_key} — échéance {due}.",
                    "en": f"{protocol.code} — {task.step_key} — due {due}.",
                },
                f"workflow-task:{task.id}:reminder:{now.date().isoformat()}",
            )
            created += int(inserted)
        if len(rows) < 500:
            break
        offset += 500
    record_audit(
        db,
        "workflow_task.reminders_evaluated",
        "workflow_task",
        "all",
        context.user.id,
        new_value={"candidates": candidates, "notifications_created": created},
        request_id=context.request_id,
        site_id=site_id,
        domain=domain,
    )
    db.commit()
    return {"candidates": candidates, "notifications_created": created}


@router.post("/tasks/{task_id}/complete")
def complete_task(
    task_id: UUID,
    payload: TaskComplete,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    task = lock_workflow_task(db, task_id)
    protocol = task_protocol(db, task)
    authorize(context, "task.complete", protocol.site_id, protocol.domain)
    if task.assignee_id != context.user.id and not can(
        context, "task.admin", protocol.site_id, protocol.domain
    ):
        raise HTTPException(status_code=403, detail="Only the assignee can complete this task")
    assert_task_actionable(db, task)
    if task.signature_required and not payload.password:
        raise HTTPException(status_code=422, detail="Re-authentication is required")
    before = task_payload(task)
    task.status = "completed"
    task.completed_at = utcnow()
    task.completion_reason = payload.reason
    task.version += 1
    db.flush()
    signature = None
    if task.signature_required:
        signature = create_signature(
            db,
            "task",
            task.id,
            "completion",
            context,
            payload.password or "",
            "password",
            context.request_id,
            mfa_code=payload.mfa_code,
        )
    record_audit(
        db,
        "workflow_task.completed",
        "workflow_task",
        task.id,
        context.user.id,
        old_value=before,
        new_value=task_payload(task),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    result = task_payload(task)
    result["signature"] = signature_payload(signature) if signature else None
    return result


@router.post("/tasks/{task_id}/delegate")
def delegate_task(
    task_id: UUID,
    payload: TaskDelegate,
    db: Session = Depends(get_db),
    context: AuthContext = Depends(get_auth_context),
    _rate_limit: None = Depends(authenticated_rate_limit("sensitive")),
) -> dict[str, Any]:
    task = lock_workflow_task(db, task_id)
    protocol = task_protocol(db, task)
    authorize(context, "task.delegate", protocol.site_id, protocol.domain)
    if task.assignee_id != context.user.id and not can(
        context, "task.admin", protocol.site_id, protocol.domain
    ):
        raise HTTPException(status_code=403, detail="Only the assignee can delegate this task")
    if task.status != "pending":
        raise HTTPException(status_code=409, detail="Completed tasks cannot be delegated")
    if not task.delegable:
        raise HTTPException(status_code=409, detail="Task delegation is forbidden")
    assignee = db.get(User, payload.assignee_id)
    if (
        assignee is None
        or not user_can_authenticate(assignee)
        or not user_has_permission(assignee, "task.complete", protocol.site_id, protocol.domain)
    ):
        raise HTTPException(status_code=422, detail="Invalid delegate")
    before = task_payload(task)
    task.assignee_id = assignee.id
    task.version += 1
    db.flush()
    record_audit(
        db,
        "workflow_task.delegated",
        "workflow_task",
        task.id,
        context.user.id,
        old_value=before,
        new_value=task_payload(task),
        reason=payload.reason,
        request_id=context.request_id,
        site_id=protocol.site_id,
        domain=protocol.domain,
    )
    db.commit()
    return task_payload(task)
