"""``tombolas.helloasso_url`` — lien billetterie HelloAsso (spec P4 R1).

Revision ID: 0054
Revises: 0053
Create Date: 2026-12-11

Le bureau stocke sur la tombola l'URL du formulaire HelloAsso de sa
billetterie (nullable ; saisie après création via la modale d'édition,
R2). Les boutons de la page detail (R3) et l'import des billets (R4)
s'appuient dessus. Aucune autre modification de schéma : la dédup de
l'import utilise l'``order_ref`` existant de ``tombola_tickets``.
"""

import sqlalchemy as sa
from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tombolas", sa.Column("helloasso_url", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("tombolas", "helloasso_url")
