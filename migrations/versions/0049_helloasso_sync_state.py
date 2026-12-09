"""HelloAsso sync state — watermark anti-backfill (single row).

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-09

Spec 2026-12-09-helloasso-integration §5 P2 (MD-2) : table
``helloasso_sync_state`` — watermark de la synchro incrémentale (dernière
date de commande importée), ligne unique id=1, mise à jour après chaque run
ayant importé au moins une adhésion.
"""

import sqlalchemy as sa
from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helloasso_sync_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("last_order_date", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("helloasso_sync_state")
