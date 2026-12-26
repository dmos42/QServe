from alembic import op

from app.models import RawDataSet

revision = "0006_raw_data"
down_revision = "0005_workflows"
branch_labels = None
depends_on = None


def upgrade() -> None:
    RawDataSet.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    RawDataSet.__table__.drop(bind=op.get_bind(), checkfirst=True)
