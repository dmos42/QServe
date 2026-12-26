import sqlalchemy as sa
from alembic import op

from app.models import WorkflowDefinition, WorkflowTask

revision = "0005_workflows"
down_revision = "0004_mfa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    WorkflowDefinition.__table__.create(bind=bind, checkfirst=True)
    WorkflowTask.__table__.create(bind=bind, checkfirst=True)
    task_columns = {column["name"] for column in sa.inspect(bind).get_columns("workflow_tasks")}
    if "position" not in task_columns:
        op.add_column(
            "workflow_tasks",
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
        )
    columns = {column["name"] for column in sa.inspect(bind).get_columns("protocols")}
    if "workflow_id" not in columns:
        op.add_column(
            "protocols",
            sa.Column(
                "workflow_id", sa.Uuid(), sa.ForeignKey("workflow_definitions.id"), nullable=True
            ),
        )
    if "workflow_snapshot" not in columns:
        op.add_column("protocols", sa.Column("workflow_snapshot", sa.JSON(), nullable=True))
    if "workflow_hash" not in columns:
        op.add_column("protocols", sa.Column("workflow_hash", sa.String(length=64), nullable=True))


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("protocols")}
    for name in ("workflow_hash", "workflow_snapshot", "workflow_id"):
        if name in columns:
            op.drop_column("protocols", name)
    WorkflowTask.__table__.drop(bind=bind, checkfirst=True)
    WorkflowDefinition.__table__.drop(bind=bind, checkfirst=True)
