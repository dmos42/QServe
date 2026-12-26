from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_concurrency_hardening"
down_revision: str | None = "0008_restore_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT_NAME = "uq_workflow_task_assignee"


def constraint_exists() -> bool:
    return any(
        item.get("name") == CONSTRAINT_NAME
        for item in sa.inspect(op.get_bind()).get_unique_constraints("workflow_tasks")
    )


def upgrade() -> None:
    if constraint_exists():
        return
    duplicate = op.get_bind().execute(
        sa.text(
            """
            SELECT protocol_id, stage, step_key, assignee_id
            FROM workflow_tasks
            GROUP BY protocol_id, stage, step_key, assignee_id
            HAVING COUNT(*) > 1
            LIMIT 1
            """
        )
    ).first()
    if duplicate is not None:
        raise RuntimeError(
            "Duplicate workflow tasks require controlled remediation before migration 0009"
        )
    with op.batch_alter_table("workflow_tasks") as batch_op:
        batch_op.create_unique_constraint(
            CONSTRAINT_NAME,
            ["protocol_id", "stage", "step_key", "assignee_id"],
        )


def downgrade() -> None:
    if not constraint_exists():
        return
    with op.batch_alter_table("workflow_tasks") as batch_op:
        batch_op.drop_constraint(CONSTRAINT_NAME, type_="unique")
