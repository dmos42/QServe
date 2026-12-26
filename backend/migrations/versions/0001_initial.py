from alembic import op
from sqlalchemy import text

from app import models
from app.db import Base

MODEL_MODULE = models

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind)
    bind.execute(
        text(
            "INSERT INTO audit_chain (id, last_hash, last_event_id) VALUES (1, '0000000000000000000000000000000000000000000000000000000000000000', NULL)"
        )
    )
    if bind.dialect.name == "postgresql":
        bind.execute(
            text("""
            CREATE FUNCTION qserve_prevent_mutation() RETURNS trigger AS $$
            BEGIN
                RAISE EXCEPTION 'immutable GxP record';
            END;
            $$ LANGUAGE plpgsql
        """)
        )
        for table in ("audit_events", "protocol_results", "signatures", "sync_events"):
            bind.execute(
                text(f"""
                CREATE TRIGGER {table}_immutable
                BEFORE UPDATE OR DELETE ON {table}
                FOR EACH ROW EXECUTE FUNCTION qserve_prevent_mutation()
            """)
            )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        for table in ("audit_events", "protocol_results", "signatures", "sync_events"):
            bind.execute(text(f"DROP TRIGGER IF EXISTS {table}_immutable ON {table}"))
        bind.execute(text("DROP FUNCTION IF EXISTS qserve_prevent_mutation()"))
    Base.metadata.drop_all(bind=bind)
