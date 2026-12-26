from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.audit import record_audit
from app.dependencies import AuthContext, user_has_permission
from app.models import Protocol, ProtocolStatus, User, UserRole, WorkflowTask, utcnow
from app.security import as_utc, user_can_authenticate
from app.services.concurrency import lock_protocol
from app.services.notifications import create_notification

TASK_MODES = {"parallel", "sequential"}
STATUSES = {item.value for item in ProtocolStatus}


def validate_workflow_definition(definition: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(definition, dict):
        raise ValueError("Workflow definition must be an object")
    transitions = definition.get("transitions")
    if not isinstance(transitions, dict) or not transitions:
        raise ValueError("Workflow transitions are required")
    for current, targets in transitions.items():
        if current not in STATUSES or not isinstance(targets, list) or not targets:
            raise ValueError("Invalid workflow transition")
        if any(target not in STATUSES for target in targets):
            raise ValueError("Invalid workflow target status")
    permissions = definition.get("permissions", {})
    if not isinstance(permissions, dict) or any(
        key not in STATUSES or not isinstance(value, str) or not value
        for key, value in permissions.items()
    ):
        raise ValueError("Invalid workflow permissions")
    tasks = definition.get("tasks", [])
    if not isinstance(tasks, list):
        raise ValueError("Workflow tasks must be a list")
    keys: set[tuple[str, str]] = set()
    for task in tasks:
        if not isinstance(task, dict):
            raise ValueError("Invalid workflow task")
        key = task.get("key")
        stage = task.get("stage")
        if (
            not isinstance(key, str)
            or not key
            or not isinstance(stage, str)
            or stage not in STATUSES
        ):
            raise ValueError("Invalid workflow task key or stage")
        if (stage, key) in keys:
            raise ValueError("Workflow task keys must be unique per stage")
        keys.add((stage, key))
        if task.get("mode", "parallel") not in TASK_MODES:
            raise ValueError("Invalid workflow task mode")
        assignees = task.get("assignees", [])
        roles = task.get("assignee_roles", [])
        if (
            not isinstance(assignees, list)
            or not isinstance(roles, list)
            or not assignees
            and not roles
        ):
            raise ValueError("Workflow task assignees are required")
        try:
            for assignee in assignees:
                UUID(str(assignee))
        except ValueError as exc:
            raise ValueError("Invalid workflow assignee") from exc
        if any(not isinstance(role, str) or not role for role in roles):
            raise ValueError("Invalid workflow assignee role")
        if (
            not isinstance(task.get("required", True), bool)
            or not isinstance(task.get("delegable", True), bool)
            or not isinstance(task.get("signature_required", False), bool)
        ):
            raise ValueError("Invalid workflow task flags")
        due_days = task.get("due_days")
        if due_days is not None and (
            not isinstance(due_days, int) or due_days < 0 or due_days > 365
        ):
            raise ValueError("Invalid workflow task due_days")
    return deepcopy(definition)


def workflow_payload(workflow: Any) -> dict[str, Any]:
    return {
        "id": str(workflow.id),
        "code": workflow.code,
        "version": workflow.version,
        "domain": workflow.domain,
        "site_id": str(workflow.site_id) if workflow.site_id else None,
        "status": workflow.status,
        "definition": workflow.definition,
        "content_hash": workflow.content_hash,
        "created_by": str(workflow.created_by),
        "effective_at": workflow.effective_at.isoformat() if workflow.effective_at else None,
        "retired_at": workflow.retired_at.isoformat() if workflow.retired_at else None,
        "created_at": workflow.created_at.isoformat(),
        "updated_at": workflow.updated_at.isoformat(),
    }


def task_payload(task: WorkflowTask) -> dict[str, Any]:
    return {
        "id": str(task.id),
        "protocol_id": str(task.protocol_id),
        "stage": task.stage,
        "step_key": task.step_key,
        "position": task.position,
        "assignee_id": str(task.assignee_id),
        "status": task.status,
        "mode": task.mode,
        "delegable": task.delegable,
        "signature_required": task.signature_required,
        "definition": task.definition,
        "due_at": task.due_at.isoformat() if task.due_at else None,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
        "completion_reason": task.completion_reason,
        "version": task.version,
        "created_by": str(task.created_by),
        "created_at": task.created_at.isoformat(),
        "updated_at": task.updated_at.isoformat(),
    }


def role_assignment_matches(
    assignment: UserRole,
    role_names: set[str],
    protocol: Protocol,
    now: datetime,
) -> bool:
    permissions = assignment.role.permissions or []
    granted = (
        "task.complete" in permissions
        or "*" in permissions
        or any(item.endswith(".*") and "task.complete".startswith(item[:-1]) for item in permissions)
    )
    return (
        assignment.role.name in role_names
        and granted
        and (assignment.expires_at is None or as_utc(assignment.expires_at) > now)
        and (assignment.site_id is None or assignment.site_id == protocol.site_id)
        and (assignment.domain is None or assignment.domain == protocol.domain)
    )


def resolve_assignees(db: Session, protocol: Protocol, definition: dict[str, Any]) -> list[User]:
    users = (
        db.scalars(select(User).options(joinedload(User.roles).joinedload(UserRole.role)))
        .unique()
        .all()
    )
    explicit = {str(value) for value in definition.get("assignees", [])}
    roles = set(definition.get("assignee_roles", []))
    resolved: dict[UUID, User] = {}
    now = utcnow()
    for user in users:
        if not user_can_authenticate(user) or not user_has_permission(
            user, "task.complete", protocol.site_id, protocol.domain
        ):
            continue
        explicit_match = str(user.id) in explicit
        role_match = any(
            role_assignment_matches(assignment, roles, protocol, now)
            for assignment in user.roles
        )
        if explicit_match or role_match:
            resolved[user.id] = user
    missing = explicit - {str(user.id) for user in resolved.values()}
    if missing:
        raise ValueError("One or more assignees are inactive or lack task.complete")
    if not resolved:
        raise ValueError("No active assignee resolves for workflow task")
    return sorted(resolved.values(), key=lambda user: str(user.id))


def create_tasks_for_stage(
    db: Session, protocol: Protocol, stage: str, context: AuthContext
) -> list[WorkflowTask]:
    protocol = lock_protocol(db, protocol.id)
    snapshot = protocol.workflow_snapshot or {}
    definitions = [item for item in snapshot.get("tasks", []) if item.get("stage") == stage]
    created: list[WorkflowTask] = []
    for position, definition in enumerate(definitions):
        assignees = resolve_assignees(db, protocol, definition)
        for assignee in assignees:
            existing = db.scalar(
                select(WorkflowTask).where(
                    WorkflowTask.protocol_id == protocol.id,
                    WorkflowTask.stage == stage,
                    WorkflowTask.step_key == definition["key"],
                    WorkflowTask.assignee_id == assignee.id,
                )
            )
            if existing is not None:
                continue
            due_days = definition.get("due_days")
            task = WorkflowTask(
                protocol_id=protocol.id,
                stage=stage,
                step_key=definition["key"],
                position=position,
                assignee_id=assignee.id,
                mode=definition.get("mode", "parallel"),
                delegable=definition.get("delegable", True),
                signature_required=definition.get("signature_required", False),
                definition=deepcopy(definition),
                due_at=utcnow() + timedelta(days=due_days) if due_days is not None else None,
                created_by=context.user.id,
            )
            db.add(task)
            db.flush()
            created.append(task)
            record_audit(
                db,
                "workflow_task.created",
                "workflow_task",
                task.id,
                context.user.id,
                new_value=task_payload(task),
                request_id=context.request_id,
                site_id=protocol.site_id,
                domain=protocol.domain,
            )
            due = task.due_at.isoformat() if task.due_at else "—"
            create_notification(
                db,
                assignee,
                "workflow.task.assigned",
                {"fr": "Nouvelle tâche de workflow", "en": "New workflow task"},
                {
                    "fr": f"{protocol.code} — {task.step_key} — échéance {due}.",
                    "en": f"{protocol.code} — {task.step_key} — due {due}.",
                },
                f"workflow-task:{task.id}:assigned",
            )
    return created


def assert_stage_tasks(db: Session, protocol: Protocol, stage: str) -> None:
    snapshot = protocol.workflow_snapshot or {}
    definitions = [
        item
        for item in snapshot.get("tasks", [])
        if item.get("stage") == stage and item.get("required", True)
    ]
    for definition in definitions:
        tasks = db.scalars(
            select(WorkflowTask).where(
                WorkflowTask.protocol_id == protocol.id,
                WorkflowTask.stage == stage,
                WorkflowTask.step_key == definition["key"],
            )
        ).all()
        if not tasks or any(task.status != "completed" for task in tasks):
            raise HTTPException(
                status_code=409, detail=f"Required workflow task {definition['key']} is incomplete"
            )


def assert_task_actionable(db: Session, task: WorkflowTask) -> None:
    if task.status != "pending":
        raise HTTPException(status_code=409, detail="Workflow task is already completed")
    if task.mode != "sequential":
        return
    earlier = db.scalars(
        select(WorkflowTask)
        .where(
            WorkflowTask.protocol_id == task.protocol_id,
            WorkflowTask.stage == task.stage,
            WorkflowTask.mode == "sequential",
            WorkflowTask.position < task.position,
            WorkflowTask.status != "completed",
        )
        .order_by(WorkflowTask.position)
    ).first()
    if earlier is not None:
        raise HTTPException(status_code=409, detail="An earlier sequential task is incomplete")


def task_protocol(db: Session, task: WorkflowTask) -> Protocol:
    protocol = db.get(Protocol, task.protocol_id)
    if protocol is None:
        raise HTTPException(status_code=404, detail="Protocol not found")
    return protocol
