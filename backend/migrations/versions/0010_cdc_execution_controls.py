from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_cdc_execution_controls"
down_revision: str | None = "0009_concurrency_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("protocols") as batch_op:
        batch_op.add_column(
            sa.Column("prefill_values", sa.JSON(), nullable=False, server_default=sa.text("'{}'"))
        )
    with op.batch_alter_table("deviations") as batch_op:
        batch_op.add_column(sa.Column("due_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.create_index("ix_deviations_due_at", ["due_at"])


def downgrade() -> None:
    with op.batch_alter_table("deviations") as batch_op:
        batch_op.drop_index("ix_deviations_due_at")
        batch_op.drop_column("due_at")
    with op.batch_alter_table("protocols") as batch_op:
        batch_op.drop_column("prefill_values")
