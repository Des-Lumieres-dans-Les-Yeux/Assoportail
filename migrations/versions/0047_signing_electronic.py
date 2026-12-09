"""Electronic-signature audit columns on signing_requests.

Revision ID: 0047
Revises: 0046
Create Date: 2026-12-09

Spec 2026-12-09-signature-electronique §3 : signature_method
('drawn'|'imported'|'scan'), sign_ip, consent_version et
signature_document_id (FK documents SET NULL, nom aligné sur le nom par
défaut de SQLAlchemy pour que l'autogenerate Alembic reste silencieux).
"""

import sqlalchemy as sa
from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("signing_requests", sa.Column("signature_method", sa.String(20), nullable=True))
    op.add_column("signing_requests", sa.Column("sign_ip", sa.String(45), nullable=True))
    op.add_column("signing_requests", sa.Column("consent_version", sa.String(20), nullable=True))
    op.add_column(
        "signing_requests",
        sa.Column("signature_document_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "signing_requests_signature_document_id_fkey",
        "signing_requests",
        "documents",
        ["signature_document_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        "signing_requests_signature_document_id_fkey", "signing_requests", type_="foreignkey"
    )
    op.drop_column("signing_requests", "signature_document_id")
    op.drop_column("signing_requests", "consent_version")
    op.drop_column("signing_requests", "sign_ip")
    op.drop_column("signing_requests", "signature_method")
