"""Add free-text « soutien » field to machines.

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-08

Spec 2026-12-08-machine-soutien : champ texte libre (soutien de la machine),
nullable, Text sans borne en DB — la borne de 2000 caractères est côté
formulaire uniquement (cf. MachineForm.soutien).
"""

from alembic import op
import sqlalchemy as sa

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("machines", sa.Column("soutien", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("machines", "soutien")
