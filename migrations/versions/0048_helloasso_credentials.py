"""HelloAsso OAuth2 credentials table (single row).

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-09

Spec 2026-12-09-helloasso-integration §5 P1.3 : table
``helloasso_credentials`` — refresh_token rotatif de l'API HelloAsso v5
chiffré MultiFernet (``ENCRYPTION_KEYS``), son expiration et ``updated_at``.
Pattern ``google_app_credentials`` (ligne unique id=1).
"""

import sqlalchemy as sa
from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "helloasso_credentials",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("refresh_token_encrypted", sa.Text(), nullable=False),
        sa.Column("refresh_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("helloasso_credentials")
