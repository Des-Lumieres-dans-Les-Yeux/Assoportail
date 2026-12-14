"""Droits par rôle : table ``role_permissions``, ``users.permissions`` supprimée.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-14

Les droits ne sont plus portés par chaque compte : la matrice rôle ×
catégorie (page « Droits par rôle », bureau) décide pour tous les membres
actifs et tous les membres soutien ; le bureau a toujours tout. Décision
utilisateur 2026-12-14 : « rôle seul » — les réglages individuels sont
abandonnés.

Upgrade : création de la table, une ligne par rôle réglable avec les droits
par défaut (membre actif : tout sauf membres / trésorerie / mailing ;
soutien : rien), puis suppression de ``users.permissions``.
Downgrade : la colonne est recréée et chaque compte reçoit les droits de
son rôle (bureau : tout), puis la table est supprimée.
"""

import json
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None

_ALL = [
    "machines",
    "events",
    "centers",
    "tasks",
    "meetings",
    "documents",
    "members",
    "treasury",
    "mailbox",
    "mailing",
    "social",
    "polls",
]
_BUREAU_ONLY = {"members", "treasury", "mailing"}
_DEFAULTS = {
    "member": [p for p in _ALL if p not in _BUREAU_ONLY],
    "soutien": [],
}


def upgrade() -> None:
    op.create_table(
        "role_permissions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("permissions", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "updated_by_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("role", name="role_permissions_role_key"),
    )
    table = sa.table(
        "role_permissions",
        sa.column("role", sa.String),
        sa.column("permissions", sa.JSON),
        sa.column("updated_at", sa.DateTime(timezone=True)),
    )
    now = datetime.now(UTC)
    op.bulk_insert(
        table,
        [
            {"role": role, "permissions": perms, "updated_at": now}
            for role, perms in _DEFAULTS.items()
        ],
    )
    op.drop_column("users", "permissions")


def downgrade() -> None:
    op.add_column(
        "users",
        sa.Column("permissions", sa.JSON(), nullable=False, server_default="[]"),
    )
    conn = op.get_bind()
    rows = conn.execute(sa.text("SELECT role, permissions FROM role_permissions")).fetchall()
    by_role = {r[0]: (r[1] if isinstance(r[1], list) else json.loads(r[1])) for r in rows}
    by_role["bureau"] = _ALL
    for role, perms in by_role.items():
        conn.execute(
            sa.text("UPDATE users SET permissions = CAST(:p AS json) WHERE role = :r"),
            {"p": json.dumps(perms), "r": role},
        )
    op.alter_column("users", "permissions", server_default=None)
    op.drop_table("role_permissions")
