from collections.abc import Sequence
from uuid import UUID, uuid4

import sqlalchemy as sa
from alembic import op

from app.models import ImportBatchScope

revision: str = "0013_import_reconciliation"
down_revision: str | None = "0012_alert_thresholds"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    ImportBatchScope.__table__.create(bind=bind, checkfirst=True)
    batches = sa.table(
        "import_batches",
        sa.column("id", sa.Uuid),
        sa.column("report", sa.JSON),
    )
    scopes = sa.table(
        "import_batch_scopes",
        sa.column("id", sa.Uuid),
        sa.column("batch_id", sa.Uuid),
        sa.column("site_id", sa.Uuid),
        sa.column("domain", sa.String),
    )
    rows = bind.execute(sa.select(batches.c.id, batches.c.report)).mappings().all()
    for row in rows:
        report = row["report"] if isinstance(row["report"], dict) else {}
        entries = report.get("scopes", [])
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_site = entry.get("site_id")
            try:
                site_id = UUID(str(raw_site)) if raw_site else None
            except ValueError:
                continue
            domain = entry.get("domain")
            bind.execute(
                scopes.insert().values(
                    id=uuid4(),
                    batch_id=row["id"],
                    site_id=site_id,
                    domain=domain if isinstance(domain, str) else None,
                )
            )


def downgrade() -> None:
    ImportBatchScope.__table__.drop(bind=op.get_bind(), checkfirst=True)
