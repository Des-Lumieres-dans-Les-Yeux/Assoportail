"""HelloAsso sync hotfix : dédup par item (R5).

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-10

Spec 2026-12-10-helloasso-hotfix-sync R5 :
  - ``memberships.helloasso_item_id`` — clé de dédup de la synchro (unique,
    nullable : adhésions cash / déclarées à la main sans item HelloAsso).
    Une commande peut porter plusieurs adhérents (constat prod 2026-12-10
    Fait 2) : la dédup par commande n'en importait qu'un ;
  - ``memberships.helloasso_order_id`` — la contrainte UNIQUE saute, la
    colonne reste informative (index simple, convention ``ix_``).

Noms de contraintes RÉELS inspectés sur la base de test
(``sqlalchemy.inspect``, 2026-12-10) : l'``UniqueConstraint`` sans nom de la
migration 0001 a été nommée par PostgreSQL ``memberships_helloasso_order_id_key``
— c'est ce nom (et lui seul) que le drop/restore utilise.
"""

import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Retire l'unique sur helloasso_order_id (nom réel inspecté sur la base).
    op.drop_constraint("memberships_helloasso_order_id_key", "memberships", type_="unique")
    # La colonne reste informative : index simple (convention ix_ du projet).
    op.create_index("ix_memberships_helloasso_order_id", "memberships", ["helloasso_order_id"])
    # Nouvelle clé de dédup : index UNIQUE (même mécanique que ix_users_email).
    op.add_column("memberships", sa.Column("helloasso_item_id", sa.Integer(), nullable=True))
    op.create_index(
        "ix_memberships_helloasso_item_id",
        "memberships",
        ["helloasso_item_id"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("ix_memberships_helloasso_item_id", table_name="memberships")
    op.drop_column("memberships", "helloasso_item_id")
    op.drop_index("ix_memberships_helloasso_order_id", table_name="memberships")
    # Restauration symétrique : l'unique d'origine, même nom que la migration 0001.
    op.create_unique_constraint(
        "memberships_helloasso_order_id_key", "memberships", ["helloasso_order_id"]
    )
