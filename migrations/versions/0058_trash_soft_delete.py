"""Corbeille contenu annulable : ``deleted_at`` / ``deleted_by_id`` sur les
trois tables soft-deletable (documents, social_post_images, center_feedbacks).

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-21

Spec 2026-12-20-corbeille-contenu R1 : la corbeille remplace la suppression
immédiate pour ces trois types de contenu. ``deleted_at`` est indexé (purge
quotidien + filtres des listings) ; ``deleted_by_id`` est en SET NULL pour
que l'attribution du panneau survive à la suppression d'un compte.

Upgrade : deux colonnes, un index et une clé étrangère par table.
Downgrade : constraint, index puis colonnes supprimés.
"""

import sqlalchemy as sa
from alembic import op

revision = "0058"
down_revision = "0057"
branch_labels = None
depends_on = None

_TABLES = ("documents", "social_post_images", "center_feedbacks")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(f"ix_{table}_deleted_at", table, ["deleted_at"])
        op.add_column(
            table,
            sa.Column("deleted_by_id", sa.Integer(), nullable=True),
        )
        op.create_foreign_key(
            f"{table}_deleted_by_id_fkey",
            table,
            "users",
            ["deleted_by_id"],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    for table in _TABLES:
        op.drop_constraint(f"{table}_deleted_by_id_fkey", table, type_="foreignkey")
        op.drop_column(table, "deleted_by_id")
        op.drop_index(f"ix_{table}_deleted_at", table_name=table)
        op.drop_column(table, "deleted_at")
