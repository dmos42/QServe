from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_restore_hardening"
down_revision: str | None = "0007_rate_limits"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("backup_records") as batch_op:
        batch_op.alter_column(
            "storage_uri",
            existing_type=sa.Text(),
            nullable=True,
        )


def downgrade() -> None:
    op.execute("UPDATE backup_records SET storage_uri = '' WHERE storage_uri IS NULL")
    with op.batch_alter_table("backup_records") as batch_op:
        batch_op.alter_column(
            "storage_uri",
            existing_type=sa.Text(),
            nullable=False,
        )
