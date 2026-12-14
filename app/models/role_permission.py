"""Droits par rôle — matrice rôle × catégorie gérée par le bureau.

Les droits ne sont plus portés par chaque compte : un membre actif ou un
membre soutien a exactement les catégories cochées pour son rôle sur la page
« Droits par rôle ». Le bureau a toujours tout.

Trois catégories restent réservées au bureau quelle que soit la matrice
(``BUREAU_ONLY_PERMISSIONS``) : leurs pages sont toutes protégées par
``bureau_required``, une case n'y ouvrirait rien.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db
from app.models.user import (
    MEMBER_DEFAULT_PERMISSIONS,
    MEMBER_EXCLUDED_PERMISSIONS,
    SOUTIEN_DEFAULT_PERMISSIONS,
    UserPermission,
    UserRole,
)

BUREAU_ONLY_PERMISSIONS: frozenset[str] = MEMBER_EXCLUDED_PERMISSIONS

# Catégories réglables, dans l'ordre d'affichage de la page.
EDITABLE_PERMISSIONS: tuple[str, ...] = tuple(
    p.value for p in UserPermission if p.value not in BUREAU_ONLY_PERMISSIONS
)

# Rôles réglables (le bureau a toujours tout).
CONFIGURABLE_ROLES: tuple[UserRole, ...] = (UserRole.MEMBER, UserRole.SOUTIEN)

# Droits d'un rôle tant que le bureau n'a rien enregistré (la migration
# 0057 enregistre ces mêmes valeurs).
DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    UserRole.MEMBER.value: MEMBER_DEFAULT_PERMISSIONS,
    UserRole.SOUTIEN.value: SOUTIEN_DEFAULT_PERMISSIONS,
}

# Libellés français et portée de chaque catégorie (page « Droits par rôle »).
PERMISSION_LABELS: dict[str, tuple[str, str]] = {
    "events": ("Événements", "Liste, fiches, inscription aux créneaux, notes de frais"),
    "polls": ("Sondages", "Consultation et vote"),
    "documents": ("Galerie", "Photos et vidéos, dépôt de médias"),
    "machines": ("Machines", "Parc, fiches, signalements, documents des machines"),
    "centers": ("Centres", "Centres partenaires, conventions, livre d'or"),
    "tasks": ("Tâches", "Liste, prise en charge, commentaires"),
    "meetings": ("Réunions", "Ordres du jour et comptes rendus"),
    "mailbox": ("Boîte mail", "Boîte de réception partagée"),
    "social": ("Réseaux sociaux", "Préparation et publication des posts"),
    "members": ("Membres", "Annuaire et fiches des membres"),
    "treasury": ("Trésorerie", "Transactions, factures, reçus fiscaux"),
    "mailing": ("Mailing", "Campagnes d'emails"),
}


class RolePermission(db.Model):
    """Catégories accordées à un rôle (une ligne par rôle réglable)."""

    __tablename__ = "role_permissions"
    __auditable__ = True
    __table_args__ = (UniqueConstraint("role", name="role_permissions_role_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    permissions: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
    updated_by_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    updated_by = relationship("User", foreign_keys=[updated_by_id])

    def __repr__(self) -> str:
        return f"<RolePermission {self.role} {sorted(self.permissions or [])}>"


def _load_role_permissions(role: str) -> frozenset[str]:
    row = db.session.scalars(db.select(RolePermission).where(RolePermission.role == role)).first()
    stored = DEFAULT_ROLE_PERMISSIONS.get(role, frozenset()) if row is None else row.permissions
    return frozenset(p for p in (stored or []) if p in EDITABLE_PERMISSIONS)


def permissions_for_role(role: UserRole | str) -> frozenset[str]:
    """Catégories accordées à *role* (mise en cache le temps d'une requête)."""
    from flask import g, has_app_context

    role_value = role.value if isinstance(role, UserRole) else str(role)
    if role_value == UserRole.BUREAU.value:
        return frozenset(p.value for p in UserPermission)
    if not has_app_context():
        return DEFAULT_ROLE_PERMISSIONS.get(role_value, frozenset())
    cache: dict[str, frozenset[str]] = g.setdefault("_role_permissions_cache", {})
    if role_value not in cache:
        cache[role_value] = _load_role_permissions(role_value)
    return cache[role_value]


def save_role_permissions(
    matrix: dict[str, set[str]], updated_by_id: int | None
) -> dict[str, frozenset[str]]:
    """Enregistre la matrice (rôles réglables seulement, catégories réglables
    seulement) et renvoie ce qui a été enregistré. Le commit reste à l'appelant."""
    from flask import g, has_app_context

    saved: dict[str, frozenset[str]] = {}
    for role in CONFIGURABLE_ROLES:
        perms = sorted(p for p in matrix.get(role.value, set()) if p in EDITABLE_PERMISSIONS)
        row = db.session.scalars(
            db.select(RolePermission).where(RolePermission.role == role.value)
        ).first()
        if row is None:
            row = RolePermission(role=role.value)
            db.session.add(row)
        row.permissions = perms
        row.updated_by_id = updated_by_id
        saved[role.value] = frozenset(perms)
    if has_app_context():
        g.pop("_role_permissions_cache", None)
    return saved
