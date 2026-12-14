"""Unit tests — RBAC « Membre soutien » : enum, permissions, rôle (spec R1).

Contrat : specs/2026-12-10-rbac-soutiens.md §3 point 2 :
  - ``UserRole.SOUTIEN`` existe (migration 0052 côté PG — testé séparément
    dans ``test_rbac_soutien_migration.py``) ;
  - ``SOUTIEN_DEFAULT_PERMISSIONS`` est un frozenset VIDE : aucun droit
    granulaire pour le soutien ;
  - ``has_permission`` : soutien → False sur TOUS les droits ; bureau →
    True sur tous ; membre → liste explicite inchangée ;
  - propriété ``is_soutien`` miroir de ``is_bureau``.

Données 100 % fictives ; aucun appel réseau ; pas de base (objets User
désattachés — ``has_permission`` ne lit que ``role`` / ``permissions``).
"""

from __future__ import annotations

from app.models.user import (
    BUREAU_DEFAULT_PERMISSIONS,
    MEMBER_DEFAULT_PERMISSIONS,
    SOUTIEN_DEFAULT_PERMISSIONS,
    User,
    UserPermission,
    UserRole,
)


class TestSoutienRole:
    """Enum ``user_role`` étendu + permissions par défaut du soutien."""

    def test_enum_contains_soutien(self) -> None:
        assert UserRole.SOUTIEN == "soutien"
        assert {r.value for r in UserRole} == {"member", "bureau", "soutien"}

    def test_soutien_default_permissions_empty_frozenset(self) -> None:
        """R1 : le soutien n'a AUCUN droit granulaire."""
        assert isinstance(SOUTIEN_DEFAULT_PERMISSIONS, frozenset)
        assert len(SOUTIEN_DEFAULT_PERMISSIONS) == 0

    def test_member_and_bureau_defaults_unchanged(self) -> None:
        """Non-régression : les défauts existants sont intacts."""
        assert BUREAU_DEFAULT_PERMISSIONS == frozenset(p.value for p in UserPermission)
        assert MEMBER_DEFAULT_PERMISSIONS == frozenset(p.value for p in UserPermission) - frozenset(
            {"treasury", "members", "mailing"}
        )


def _user(role: UserRole) -> User:
    """User désattaché (pas de session) — seul ``has_permission`` est testé.

    Hors contexte d'application, les droits d'un rôle sont ses droits par
    défaut (aucune matrice enregistrée à lire).
    """
    return User(
        email="role@test.example",
        first_name="Test",
        last_name="Role",
        role=role,
    )


class TestHasPermission:
    """``has_permission`` : droits du rôle (2026-12-14 : plus de liste par compte)."""

    def test_soutien_has_no_permission_by_default(self) -> None:
        soutien = _user(UserRole.SOUTIEN)
        assert soutien.effective_permissions == []
        for permission in UserPermission:
            assert soutien.has_permission(permission) is False, permission.value

    def test_bureau_has_every_permission(self) -> None:
        bureau = _user(UserRole.BUREAU)
        for permission in UserPermission:
            assert bureau.has_permission(permission) is True, permission.value

    def test_member_has_member_defaults(self) -> None:
        member = _user(UserRole.MEMBER)
        assert set(member.effective_permissions) == set(MEMBER_DEFAULT_PERMISSIONS)
        assert member.has_permission(UserPermission.EVENTS) is True
        assert member.has_permission(UserPermission.TREASURY) is False
        assert member.has_permission(UserPermission.MEMBERS) is False


class TestIsSoutien:
    """Propriété ``is_soutien`` — miroir de ``is_bureau``."""

    def test_is_soutien_true_only_for_soutien_role(self) -> None:
        assert _user(UserRole.SOUTIEN).is_soutien is True
        assert _user(UserRole.MEMBER).is_soutien is False
        assert _user(UserRole.BUREAU).is_soutien is False

    def test_is_bureau_unchanged(self) -> None:
        assert _user(UserRole.BUREAU).is_bureau is True
        assert _user(UserRole.SOUTIEN).is_bureau is False


class TestRoleLabels:
    """Libellés français explicites des trois rôles (spec R1)."""

    def test_role_labels_mapping(self) -> None:
        from app.models.user import USER_ROLE_LABELS

        assert USER_ROLE_LABELS[UserRole.BUREAU] == "Bureau"
        assert USER_ROLE_LABELS[UserRole.MEMBER] == "Membre actif"
        assert USER_ROLE_LABELS[UserRole.SOUTIEN] == "Membre soutien"
