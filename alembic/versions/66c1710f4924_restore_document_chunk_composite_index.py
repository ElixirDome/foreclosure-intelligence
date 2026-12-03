"""restore document chunk composite index

Revision ID: 66c1710f4924
Revises: 881ea67e2433
Create Date: 2026-10-21 06:29:50.161563

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '66c1710f4924'
down_revision: Union[str, Sequence[str], None] = '881ea67e2433'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEX_NAME = "ix_document_chunks_document_id_chunk_index"
TABLE_NAME = "document_chunks"
EXPECTED_COLUMNS = ["document_id", "chunk_index"]


def upgrade() -> None:
    """Ensure the unique composite index on document_chunks(document_id, chunk_index) exists with exact definition."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    existing = next(
        (ix for ix in inspector.get_indexes(TABLE_NAME) if ix.get("name") == INDEX_NAME),
        None,
    )
    if existing is not None:
        is_unique = bool(existing.get("unique"))
        columns = list(existing.get("column_names") or [])
        if is_unique and columns == EXPECTED_COLUMNS:
            return
        op.drop_index(INDEX_NAME, table_name=TABLE_NAME)

    op.create_index(
        INDEX_NAME,
        TABLE_NAME,
        EXPECTED_COLUMNS,
        unique=True,
    )


def downgrade() -> None:
    """No-op: ix_document_chunks_document_id_chunk_index is owned by revision c4e8d1a0b2f3."""
    pass
