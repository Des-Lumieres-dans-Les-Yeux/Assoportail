"""RBAC « Membre soutien » : enum user_role + suppression helloasso_supporters.

Revision ID: 0052
Revises: 0051
Create Date: 2026-12-10

Spec 2026-12-10-rbac-soutiens R5 :
  - ``ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'soutien'`` — dans un
    ``autocommit_block`` (PostgreSQL interdit d'utiliser une valeur d'enum
    ajoutée dans la transaction courante) ;
  - ``DROP TABLE helloasso_supporters`` — la table « soutien sans compte »
    (P2b-1) est remplacée par le chemin unique R3 (tout item monte un
    compte) ; la prod avait 0 ligne au moment de la spec.

Downgrade symétrique : table ``helloasso_supporters`` recréée VIDE (même
forme que la migration 0050) + valeur ``soutien`` retirée de l'enum par
recréation du type. PostgreSQL ne sait pas retirer une valeur d'enum : si
des utilisateurs ``role='soutien'`` existent, le ``ALTER TABLE users ALTER
COLUMN role TYPE ...`` échoue bruyamment (erreur de cast) — comportement
voulu, le downgrade n'écrase aucune donnée.
"""

import sqlalchemy as sa
from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'soutien'")
    op.drop_table("helloasso_supporters")


def downgrade() -> None:
    # Table recréée vide (forme identique à la migration 0050).
    op.create_table(
        "helloasso_supporters",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("helloasso_item_id", sa.Integer(), nullable=False),
        sa.Column("helloasso_order_id", sa.String(length=100), nullable=False),
        sa.Column("first_name", sa.String(length=100), nullable=False),
        sa.Column("last_name", sa.String(length=100), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("amount", sa.Numeric(10, 2), nullable=False),
        sa.Column("order_date", sa.Date(), nullable=False),
        sa.Column("started_at", sa.Date(), nullable=False),
        sa.Column("expires_at", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("helloasso_item_id"),
    )
    op.create_index(
        "ix_helloasso_supporters_helloasso_order_id",
        "helloasso_supporters",
        ["helloasso_order_id"],
    )
    # Retrait de la valeur « soutien » : recréation du type (seule technique
    # PostgreSQL). ÉCHEC BRUYANT si une ligne users porte encore « soutien »
    # (le cast role::text::user_role refuse la valeur inconnue).
    op.execute("ALTER TYPE user_role RENAME TO user_role_old")
    op.execute("CREATE TYPE user_role AS ENUM ('member', 'bureau')")
    op.execute("ALTER TABLE users ALTER COLUMN role TYPE user_role USING role::text::user_role")
    op.execute("DROP TYPE user_role_old")
