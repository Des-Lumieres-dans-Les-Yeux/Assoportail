"""Session version for password-change invalidation (spec 2026-12-05-auth-lot1, MD-3).

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-05

Every password change bumps ``users.session_version``; sessions carrying an
older version are closed and the account's API tokens are revoked.
"""

from alembic import op
import sqlalchemy as sa

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("session_version", sa.Integer(), nullable=False, server_default="1"),
    )


def downgrade() -> None:
    op.drop_column("users", "session_version")
