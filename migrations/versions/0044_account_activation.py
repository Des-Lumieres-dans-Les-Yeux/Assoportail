"""Single-use account-activation tokens (spec 2026-12-05-auth-lot1, MD-1).

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-05

Accounts created or reset by the bureau no longer receive a temporary
password: only the SHA-256 hash of the activation token (and its expiry)
is stored, the plaintext token lives solely inside the emailed link.
"""

from alembic import op
import sqlalchemy as sa

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("activation_token_hash", sa.String(64), nullable=True))
    op.add_column(
        "users", sa.Column("activation_token_expires_at", sa.DateTime(timezone=True), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("users", "activation_token_expires_at")
    op.drop_column("users", "activation_token_hash")
