"""Table ``helloasso_pending_items`` — qualification manuelle R7.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-10

Spec 2026-12-10-rbac-soutiens R7 : les items de synchro non importés
(commande ambiguë, item sans email identifiable / malformé) sont persistés
au lieu d'un simple warning. Le bureau les qualifie via le panel
« Qualification HelloAsso » (assignation à un compte existant ou création
d'un nouveau membre). ``status`` pending → qualified|dismissed, jamais de
suppression (piste d'audit). Dédup par ``helloasso_item_id`` unique.
"""

import sqlalchemy as sa
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Les deux types enum PG (helloasso_pending_reason / _status) sont créés
    # par op.create_table (sa.Enum natif) — même mécanique que 0001.
    op.create_table(
        "helloasso_pending_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("helloasso_item_id", sa.Integer(), nullable=False),
        sa.Column("helloasso_order_id", sa.String(length=100), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=True),
        sa.Column("last_name", sa.String(length=100), nullable=True),
        sa.Column("amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("order_date", sa.Date(), nullable=False),
        sa.Column("item_name", sa.Text(), nullable=True),
        sa.Column(
            "reason",
            sa.Enum("ambiguous_order", "malformed", name="helloasso_pending_reason"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.Enum("pending", "qualified", "dismissed", name="helloasso_pending_status"),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("helloasso_item_id"),
    )
    op.create_index(
        "ix_helloasso_pending_items_helloasso_order_id",
        "helloasso_pending_items",
        ["helloasso_order_id"],
    )


def downgrade() -> None:
    op.drop_table("helloasso_pending_items")
    op.execute("DROP TYPE helloasso_pending_reason")
    op.execute("DROP TYPE helloasso_pending_status")
