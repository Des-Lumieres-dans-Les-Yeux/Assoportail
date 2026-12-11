"""``transactions.helloasso_order_id`` — clé de dédup de l'import des dons (spec P3 R1).

Revision ID: 0055
Revises: 0054
Create Date: 2026-12-11

Spec 2026-12-11-helloasso-p3-dons R1/MD-1 : une commande ``Don``
``Processed`` = une ``Transaction`` ; dédup par
``helloasso_order_id = str(order.id)`` (unique, nullable : les transactions
manuelles/event/etc. n'en ont pas — plusieurs NULL autorisés). Indexé
(convention ``ix_``, même mécanique que 0051 pour
``memberships.helloasso_item_id``). Downgrade : suppression de l'index et
de la colonne.
"""

import sqlalchemy as sa
from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("helloasso_order_id", sa.String(100), nullable=True))
    op.create_index(
        "ix_transactions_helloasso_order_id",
        "transactions",
        ["helloasso_order_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_transactions_helloasso_order_id", table_name="transactions")
    op.drop_column("transactions", "helloasso_order_id")
