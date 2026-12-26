import sqlalchemy as sa
from alembic import op

revision = "0004_mfa"
down_revision = "0003_backup_records"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("users")}
    if "mfa_secret" not in columns:
        op.add_column("users", sa.Column("mfa_secret", sa.Text(), nullable=True))
    if "mfa_enabled" not in columns:
        op.add_column(
            "users",
            sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if "mfa_recovery_hashes" not in columns:
        op.add_column(
            "users",
            sa.Column(
                "mfa_recovery_hashes", sa.JSON(), nullable=False, server_default=sa.text("'[]'")
            ),
        )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in sa.inspect(bind).get_columns("users")}
    for name in ("mfa_recovery_hashes", "mfa_enabled", "mfa_secret"):
        if name in columns:
            op.drop_column("users", name)
