"""HelloAsso supporters + portal settings (P2b-1).

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-09

Spec 2026-12-09-helloasso-p2b-soutiens §1 (R2/R3) :
  - ``helloasso_supporters`` — membres de soutien importés SANS compte
    portail (MD-A), dédup par ``helloasso_item_id`` unique (MD-E),
    ``helloasso_order_id`` indexé non unique (commandes mixtes possibles) ;
  - ``helloasso_settings`` — réglages métier portail, ligne unique id=1
    (décision 2-a : le portail prime sur le ``.env`` pour les règles métier).
"""

import sqlalchemy as sa
from alembic import op

revision = "0050"
down_revision = "0049"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helloasso_supporters",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("helloasso_item_id", sa.Integer(), nullable=False),
        sa.Column("helloasso_order_id", sa.String(length=100), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=False),
        sa.Column("last_name", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("order_date", sa.Date(), nullable=False),
        sa.Column("started_at", sa.Date(), nullable=False),
        sa.Column("expires_at", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("helloasso_item_id"),
    )
    op.create_index(
        "ix_helloasso_supporters_helloasso_order_id",
        "helloasso_supporters",
        ["helloasso_order_id"],
    )
    op.create_table(
        "helloasso_settings",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sync_enabled", sa.Boolean(), nullable=False, server_default="true"),
        sa.Column("supporter_patterns", sa.Text(), nullable=False, server_default="[]"),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("helloasso_settings")
    op.drop_table("helloasso_supporters")
