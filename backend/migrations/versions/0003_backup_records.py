from alembic import op

from app.models import BackupRecord

revision = "0003_backup_records"
down_revision = "0002_user_email"
branch_labels = None
depends_on = None


def upgrade() -> None:
    BackupRecord.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    BackupRecord.__table__.drop(bind=op.get_bind(), checkfirst=True)
