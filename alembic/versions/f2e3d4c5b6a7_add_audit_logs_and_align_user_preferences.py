"""add audit_logs table and reconcile user_preferences uniqueness

Revision ID: f2e3d4c5b6a7
Revises: 8d19e482ca67
Create Date: 2026-12-03 13:12:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f2e3d4c5b6a7"
down_revision: Union[str, Sequence[str], None] = "8d19e482ca67"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Ensure audit_logs exists and reconcile redundant constraints against SQLAlchemy models."""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    tables = set(inspector.get_table_names())

    if "audit_logs" not in tables:
        op.create_table(
            "audit_logs",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=True),
            sa.Column("action", sa.String(), nullable=False),
            sa.Column("resource_type", sa.String(), nullable=False),
            sa.Column("resource_id", sa.String(), nullable=True),
            sa.Column("details", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
        )

    audit_indexes = {ix.get("name") for ix in sa.inspect(bind).get_indexes("audit_logs")}
    for ix_name, cols in (
        ("ix_audit_logs_action", ["action"]),
        ("ix_audit_logs_resource_type", ["resource_type"]),
        ("ix_audit_logs_user_id", ["user_id"]),
    ):
        if ix_name not in audit_indexes:
            op.create_index(ix_name, "audit_logs", cols, unique=False)

    # Reconcile redundant unique constraint from earlier 99f0e1d2c3b4 runs when unique index exists
    if "user_preferences" in tables:
        pref_indexes = {ix.get("name"): ix for ix in sa.inspect(bind).get_indexes("user_preferences")}
        pref_uqs = {uq.get("name") for uq in sa.inspect(bind).get_unique_constraints("user_preferences")}
        has_unique_ix = bool(
            pref_indexes.get("ix_user_preferences_user_id")
            and pref_indexes["ix_user_preferences_user_id"].get("unique")
        )
        if has_unique_ix and "user_preferences_user_id_key" in pref_uqs:
            op.drop_constraint("user_preferences_user_id_key", "user_preferences", type_="unique")

    # Remove duplicate FK on evidence if both fk_evidence_document_chunk_id and auto-named FK coexist
    if "evidence" in tables:
        fk_names = {fk.get("name") for fk in sa.inspect(bind).get_foreign_keys("evidence")}
        if "fk_evidence_document_chunk_id" in fk_names and "evidence_document_chunk_id_fkey" in fk_names:
            op.drop_constraint("evidence_document_chunk_id_fkey", "evidence", type_="foreignkey")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "audit_logs" in set(inspector.get_table_names()):
        audit_indexes = {ix.get("name") for ix in inspector.get_indexes("audit_logs")}
        for ix_name in ("ix_audit_logs_user_id", "ix_audit_logs_resource_type", "ix_audit_logs_action"):
            if ix_name in audit_indexes:
                op.drop_index(ix_name, table_name="audit_logs")
        op.drop_table("audit_logs")
