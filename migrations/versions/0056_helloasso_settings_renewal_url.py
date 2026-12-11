"""``helloasso_settings.renewal_url`` — lien de renouvellement (spec P5 MD-1).

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-11

Spec 2026-12-11-helloasso-p5-renouvellement MD-1 : URL de la campagne
d'adhésion HelloAsso saisie par le bureau (pointage) — affichée au membre
(bouton « Renouveler mon adhésion ») et ajoutée aux emails de rappel J-30/J-7.
Nullable : vide = masqué partout (MD-2). Downgrade : suppression de la colonne.
"""

import sqlalchemy as sa
from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("helloasso_settings", sa.Column("renewal_url", sa.String(500), nullable=True))


def downgrade() -> None:
    op.drop_column("helloasso_settings", "renewal_url")
