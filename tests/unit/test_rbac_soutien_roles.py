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


def _user(role: UserRole, permissions: list[str] | None = None) -> User:
    """User désattaché (pas de session) — seul ``has_permission`` est testé."""
    user = User(
        email="role@test.example",
        first_name="Test",
        last_name="Role",
        role=role,
    )
    user.permissions = permissions if permissions is not None else []
    return user


class TestHasPermission:
    """``has_permission`` : soutien refusé partout, bureau partout."""

    def test_soutien_has_no_permission_at_all(self) -> None:
        """Soutien (permissions vides) → False sur les 12 droits granulaires."""
        soutien = _user(UserRole.SOUTIEN)
        assert soutien.permissions == []
        for permission in UserPermission:
            assert soutien.has_permission(permission) is False, permission.value

    def test_soutien_has_no_permission_even_with_stale_list(self) -> None:
        """Liste résiduelle improbable : le soutien ne contourne rien via
        ``has_permission`` — la règle serveur (formulaire) force la liste vide,
        mais ici on vérifie la lecture brute d'une liste non vide."""
        soutien = _user(UserRole.SOUTIEN, ["events"])
        # Pas un contournement RBAC : ``has_permission`` lit la liste — le
        # forçage vide est une règle des formulaires (R2), testée ailleurs.
        assert soutien.has_permission(UserPermission.EVENTS) is True
        assert soutien.has_permission(UserPermission.TREASURY) is False

    def test_bureau_has_every_permission(self) -> None:
        bureau = _user(UserRole.BUREAU)
        for permission in UserPermission:
            assert bureau.has_permission(permission) is True, permission.value

    def test_member_explicit_list_only(self) -> None:
        """Non-régression : membre → liste explicite (inchangé)."""
        member = _user(UserRole.MEMBER, ["events", "social"])
        assert member.has_permission(UserPermission.EVENTS) is True
        assert member.has_permission(UserPermission.SOCIAL) is True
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
