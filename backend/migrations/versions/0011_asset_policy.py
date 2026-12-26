from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_asset_policy"
down_revision: str | None = "0010_cdc_execution_controls"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def columns() -> set[str]:
    return {column["name"] for column in sa.inspect(op.get_bind()).get_columns("assets")}


def upgrade() -> None:
    existing = columns()
    if {"requalification_months", "risk_class"}.issubset(existing):
        return
    with op.batch_alter_table("assets") as batch_op:
        if "requalification_months" not in existing:
            batch_op.add_column(sa.Column("requalification_months", sa.Integer(), nullable=True))
        if "risk_class" not in existing:
            batch_op.add_column(sa.Column("risk_class", sa.String(length=20), nullable=True))


def downgrade() -> None:
    existing = columns()
    if not {"requalification_months", "risk_class"}.intersection(existing):
        return
    with op.batch_alter_table("assets") as batch_op:
        if "risk_class" in existing:
            batch_op.drop_column("risk_class")
        if "requalification_months" in existing:
            batch_op.drop_column("requalification_months")
