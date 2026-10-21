"""connected sources, reserve/emd, document link uniqueness, indexes

Revision ID: f1a2b3c4d5e6
Revises: c4e8d1a0b2f3
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f1a2b3c4d5e6"
down_revision: Union[str, Sequence[str], None] = "c4e8d1a0b2f3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()

    def inspector():
        # Re-inspect after each schema change.
        return sa.inspect(bind)

    # Add only missing property columns.
    columns = {c["name"] for c in inspector().get_columns("properties")}
    if "emd" not in columns:
        op.add_column("properties", sa.Column("emd", sa.Numeric(), nullable=True))

    columns = {c["name"] for c in inspector().get_columns("properties")}
    if "reserve_price" not in columns:
        op.add_column(
            "properties",
            sa.Column("reserve_price", sa.Numeric(), nullable=True),
        )

    # Create only missing indexes.
    indexes_by_table = {
        "properties": {
            i["name"] for i in inspector().get_indexes("properties")
        },
        "property_documents": {
            i["name"] for i in inspector().get_indexes("property_documents")
        },
    }

    for name, table, columns in [
        ("ix_properties_auction_date", "properties", ["auction_date"]),
        ("ix_properties_foreclosure_status", "properties", ["foreclosure_status"]),
        ("ix_properties_property_type", "properties", ["property_type"]),
        ("ix_property_documents_property_id", "property_documents", ["property_id"]),
        ("ix_property_documents_document_id", "property_documents", ["document_id"]),
    ]:
        if name not in indexes_by_table[table]:
            op.create_index(name, table, columns)

    # Add uniqueness only if missing. Do not delete existing records.
    unique_constraints = {
        c["name"]
        for c in inspector().get_unique_constraints("property_documents")
    }
    if "uq_property_document" not in unique_constraints:
        op.create_unique_constraint(
            "uq_property_document",
            "property_documents",
            ["property_id", "document_id"],
        )

    # Preserve an existing connected_sources table and its data.
    if not inspector().has_table("connected_sources"):
        op.create_table(
            "connected_sources",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("name", sa.String(), nullable=False),
            sa.Column("base_url", sa.String(), nullable=False, unique=True),
            sa.Column("adapter_key", sa.String(), nullable=False),
            sa.Column("config_json", sa.JSON(), nullable=True),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("last_run_at", sa.DateTime(), nullable=True),
            sa.Column("last_status", sa.String(), nullable=True),
        )



def downgrade() -> None:
    op.drop_table("connected_sources")
    op.drop_constraint("uq_property_document", "property_documents", type_="unique")
    op.drop_index("ix_property_documents_document_id", table_name="property_documents")
    op.drop_index("ix_property_documents_property_id", table_name="property_documents")
    op.drop_index("ix_properties_property_type", table_name="properties")
    op.drop_index("ix_properties_foreclosure_status", table_name="properties")
    op.drop_index("ix_properties_auction_date", table_name="properties")
    op.drop_column("properties", "reserve_price")
    op.drop_column("properties", "emd")
