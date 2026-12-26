from alembic import op

from app.models import RateLimitBucket

revision = "0007_rate_limits"
down_revision = "0006_raw_data"
branch_labels = None
depends_on = None


def upgrade() -> None:
    RateLimitBucket.__table__.create(bind=op.get_bind(), checkfirst=True)


def downgrade() -> None:
    RateLimitBucket.__table__.drop(bind=op.get_bind(), checkfirst=True)
