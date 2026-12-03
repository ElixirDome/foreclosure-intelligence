"""Add listing creation timestamps without backfilling older properties."""

import sqlalchemy as sa
from alembic import op

revision = "8d19e482ca67"
down_revision = "dd9a2f8bca9b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("properties", sa.Column("created_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_properties_created_at", "properties", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_properties_created_at", table_name="properties")
    op.drop_column("properties", "created_at")
