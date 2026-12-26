from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_cdc_execution_controls"
down_revision: str | None = "0009_concurrency_hardening"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def columns(table: str) -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)}


def indexes(table: str) -> set[str]:
    return {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}


def upgrade() -> None:
    if "prefill_values" not in columns("protocols"):
        with op.batch_alter_table("protocols") as batch_op:
            batch_op.add_column(
                sa.Column(
                    "prefill_values", sa.JSON(), nullable=False, server_default=sa.text("'{}'")
                )
            )
    if "due_at" not in columns("deviations"):
        with op.batch_alter_table("deviations") as batch_op:
            batch_op.add_column(sa.Column("due_at", sa.DateTime(timezone=True), nullable=True))
    if "ix_deviations_due_at" not in indexes("deviations"):
        with op.batch_alter_table("deviations") as batch_op:
            batch_op.create_index("ix_deviations_due_at", ["due_at"])


def downgrade() -> None:
    if "ix_deviations_due_at" in indexes("deviations"):
        with op.batch_alter_table("deviations") as batch_op:
            batch_op.drop_index("ix_deviations_due_at")
    if "due_at" in columns("deviations"):
        with op.batch_alter_table("deviations") as batch_op:
            batch_op.drop_column("due_at")
    if "prefill_values" in columns("protocols"):
        with op.batch_alter_table("protocols") as batch_op:
            batch_op.drop_column("prefill_values")
