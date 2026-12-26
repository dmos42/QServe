from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0012_alert_thresholds"
down_revision: str | None = "0011_asset_policy"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def has_column() -> bool:
    return any(
        column["name"] == "alert_thresholds"
        for column in sa.inspect(op.get_bind()).get_columns("assets")
    )


def upgrade() -> None:
    if has_column():
        return
    with op.batch_alter_table("assets") as batch_op:
        batch_op.add_column(
            sa.Column(
                "alert_thresholds",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'[90, 30, 7]'"),
            )
        )


def downgrade() -> None:
    if not has_column():
        return
    with op.batch_alter_table("assets") as batch_op:
        batch_op.drop_column("alert_thresholds")
