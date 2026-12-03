"""add document_chunk_id foreign key to evidence

Revision ID: ee3edbd81818
Revises: c4e8d1a0b2f3
Create Date: 2026-10-17 19:33:41.001755

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'ee3edbd81818'
down_revision: Union[str, Sequence[str], None] = 'c4e8d1a0b2f3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ensure evidence.document_chunk_id has a foreign key to document_chunks.id without duplicating an existing FK."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing_fks = inspector.get_foreign_keys("evidence")
    has_chunk_fk = any(
        fk.get("referred_table") == "document_chunks"
        and list(fk.get("constrained_columns") or []) == ["document_chunk_id"]
        and list(fk.get("referred_columns") or []) == ["id"]
        for fk in existing_fks
    )
    if not has_chunk_fk:
        op.create_foreign_key(
            "evidence_document_chunk_id_fkey",
            "evidence",
            "document_chunks",
            ["document_chunk_id"],
            ["id"],
        )


def downgrade() -> None:
    """Drop only the FK introduced by this revision if it exists."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    fk_names = {fk.get("name") for fk in inspector.get_foreign_keys("evidence")}
    if "evidence_document_chunk_id_fkey" in fk_names:
        op.drop_constraint(
            "evidence_document_chunk_id_fkey",
            "evidence",
            type_="foreignkey",
        )
