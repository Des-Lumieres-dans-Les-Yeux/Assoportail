"""Unit tests — panel « Qualification HelloAsso » (spec 2026-12-10 RBAC R7).

Contrat : specs/2026-12-10-rbac-soutiens.md R7 + §3 :
  - page ``/members/helloasso/qualification`` (bureau uniquement) listant
    les items ``pending`` de ``helloasso_pending_items`` (prénom, nom,
    montant, date commande, n° commande, produit, raison) — maquette 04 ;
  - qualification « assigner à un membre existant » : recherche/sélection
    du compte → ``Membership`` (source HELLOASSO, ``helloasso_item_id``,
    ``helloasso_order_id``, montant, dates) montée sur ce compte ; le rôle
    n'est PAS modifié ;
  - qualification « créer un nouveau membre » : prénom/nom préremplis,
    email saisi par le bureau, rôle suggéré selon l'item (motifs
    « soutien »), ``is_active`` au choix (décoché = compte en attente +
    mot de passe aléatoire + flux reset existant) ;
  - ``status=qualified`` / ``dismissed`` : l'item sort de la liste mais
    n'est JAMAIS supprimé (piste d'audit) ;
  - point d'entrée : lien depuis la page Réglages HelloAsso.

Données 100 % fictives ; aucun appel réseau ; CSRF désactivé en test.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.helloasso import (
    HelloAssoPendingItem,
    HelloAssoPendingReason,
    HelloAssoPendingStatus,
    HelloAssoSettings,
)
from app.models.member import Membership, MembershipSource
from app.models.user import MEMBER_DEFAULT_PERMISSIONS, User, UserRole
from tests.conftest import UserInfo

ORDER_DAY = date(2026, 12, 5)
EXPIRES_AT = ORDER_DAY + timedelta(days=365)

QUALIFY_URL = "/members/helloasso/qualification"


# ---------------------------------------------------------------------------
# Helpers de seed (données factices)
# ---------------------------------------------------------------------------


def _make_pending(
    app: Flask,
    *,
    item_id: int = 7201,
    order_id: str = "9101",
    first_name: str = "Claire",
    last_name: str = "Fontaine",
    amount: str = "20.00",
    order_date: date = ORDER_DAY,
    item_name: str | None = "Adhésion TEST - Membre actif",
    reason: HelloAssoPendingReason = HelloAssoPendingReason.AMBIGUOUS_ORDER,
    status: HelloAssoPendingStatus = HelloAssoPendingStatus.PENDING,
) -> int:
    with app.app_context():
        row = HelloAssoPendingItem(
            helloasso_item_id=item_id,
            helloasso_order_id=order_id,
            first_name=first_name,
            last_name=last_name,
            amount=Decimal(amount),
            order_date=order_date,
            item_name=item_name,
            reason=reason,
            status=status,
        )
        _db.session.add(row)
        _db.session.commit()
        return row.id


def _make_user(
    app: Flask,
    email: str,
    role: UserRole = UserRole.MEMBER,
    *,
    is_active: bool = True,
    permissions: list[str] | None = None,
) -> int:
    with app.app_context():
        user = User(
            email=email,
            first_name="Membre",
            last_name="Existant",
            role=role,
            is_active=is_active,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        user.permissions = permissions if permissions is not None else []
        _db.session.add(user)
        _db.session.commit()
        return user.id


def _seed_settings(app: Flask, patterns: str) -> None:
    with app.app_context():
        _db.session.add(HelloAssoSettings(id=1, supporter_patterns=patterns))
        _db.session.commit()


def _get_pending(app: Flask, item_id: int) -> HelloAssoPendingItem | None:
    """Relit la ligne pending par ``helloasso_item_id`` (snapshot scalar)."""
    with app.app_context():
        row = _db.session.execute(
            _db.select(HelloAssoPendingItem).filter_by(helloasso_item_id=item_id)
        ).scalar_one_or_none()
        if row is None:
            return None
        return _PendingSnapshot(row)


class _PendingSnapshot:
    """Copie scalaire — la session du test est fermée après lecture."""

    def __init__(self, row: HelloAssoPendingItem) -> None:
        self.id = row.id
        self.helloasso_item_id = row.helloasso_item_id
        self.status = row.status
        self.reason = row.reason


def _option_tag(body: str, value: str) -> str:
    """Renvoie la balise <option> de valeur donnée (ordre des attributs libre)."""
    for tag in re.findall(r"<option[^>]*>", body):
        if f'value="{value}"' in tag:
            return tag
    raise AssertionError(f"option value={value} introuvable")


def _memberships_for_item(app: Flask, item_id: int) -> list[Membership]:
    with app.app_context():
        return list(
            _db.session.scalars(_db.select(Membership).filter_by(helloasso_item_id=item_id))
        )


# ---------------------------------------------------------------------------
# Accès — bureau uniquement (comme les autres pages HelloAsso)
# ---------------------------------------------------------------------------


class TestQualificationAccess:
    def test_bureau_can_view(self, bureau_client: FlaskClient) -> None:
        assert bureau_client.get(QUALIFY_URL).status_code == 200

    def test_member_forbidden(self, auth_client: FlaskClient) -> None:
        assert auth_client.get(QUALIFY_URL, follow_redirects=False).status_code == 403

    def test_unauthenticated_redirected(self, client: FlaskClient) -> None:
        response = client.get(QUALIFY_URL, follow_redirects=False)
        assert response.status_code in {301, 302}
        assert "/auth/login" in response.headers["Location"]


# ---------------------------------------------------------------------------
# Liste des items pending (maquette 04)
# ---------------------------------------------------------------------------


class TestQualificationList:
    def test_lists_pending_items_with_details(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_pending(app, item_id=7201, order_id="9101", first_name="Claire", last_name="Fontaine")
        _make_pending(
            app,
            item_id=7202,
            order_id="9087",
            first_name="Nadia",
            last_name="Cherif",
            amount="15.00",
            order_date=date(2026, 12, 1),
            item_name="Adhésion TEST - Membre soutien",
            reason=HelloAssoPendingReason.MALFORMED,
        )
        body = bureau_client.get(QUALIFY_URL).data.decode()
        assert "Claire" in body and "Fontaine" in body
        assert "Nadia" in body and "Cherif" in body
        assert "20,00 €" in body
        assert "15,00 €" in body
        assert "05/12/2026" in body
        assert "01/12/2026" in body
        assert "9101" in body and "9087" in body
        assert "Adhésion TEST - Membre actif" in body
        # Raisons (maquette 04) : badge commande ambiguë + item malformé.
        assert "2 bénéficiaires sans email distinguable" in body
        assert "Item malformé" in body

    def test_qualified_and_dismissed_items_hidden(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Une fois qualifié/écarté, l'item sort de la liste (mais persiste)."""
        _make_pending(
            app,
            item_id=7201,
            first_name="Déjà",
            last_name="Traité",
            status=HelloAssoPendingStatus.QUALIFIED,
        )
        _make_pending(
            app,
            item_id=7202,
            first_name="Écarté",
            last_name="Ici",
            status=HelloAssoPendingStatus.DISMISSED,
        )
        body = bureau_client.get(QUALIFY_URL).data.decode()
        assert "Déjà Traité" not in body
        assert "Écarté Ici" not in body
        # Piste d'audit : les lignes restent en base.
        with app.app_context():
            rows = _db.session.scalars(_db.select(HelloAssoPendingItem)).all()
            assert {r.helloasso_item_id for r in rows} == {7201, 7202}

    def test_empty_state(self, bureau_client: FlaskClient) -> None:
        body = bureau_client.get(QUALIFY_URL).data.decode()
        assert "Aucun item à qualifier" in body

    def test_qualify_block_opens_for_item(self, app: Flask, bureau_client: FlaskClient) -> None:
        """``?qualify=<item_id>`` ouvre le bloc de qualification (maquette 04)."""
        _make_pending(app, item_id=7201, order_id="9101")
        body = bureau_client.get(f"{QUALIFY_URL}?qualify=7201").data.decode()
        assert "Qualifier" in body
        assert "Claire" in body and "Fontaine" in body
        assert "7201" in body and "9101" in body
        # Les deux modes (maquette 04) : membre existant / nouveau membre.
        assert 'name="mode"' in body
        assert "Assigner à un membre existant" in body
        assert "Créer un nouveau membre" in body

    def test_existing_users_listed_for_assignment(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo
    ) -> None:
        """La recherche « membre existant » propose les comptes du portail."""
        _make_pending(app)
        body = bureau_client.get(f"{QUALIFY_URL}?qualify=7201").data.decode()
        assert "Alice Dupont" in body
        assert "membre@test.com" in body

    def test_suggested_role_from_patterns(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Rôle suggéré selon l'item : motif « soutien » → Membre soutien."""
        _seed_settings(app, '["soutien"]')
        _make_pending(app, item_name="Membre de soutien TEST 2027")
        body = bureau_client.get(f"{QUALIFY_URL}?qualify=7201").data.decode()
        assert "Rôle suggéré" in body
        assert "Membre soutien" in body
        assert "selected" in _option_tag(body, "soutien")

    def test_suggested_role_default_member(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Sans motif « soutien » → rôle suggéré Membre actif."""
        _seed_settings(app, '["soutien"]')
        _make_pending(app, item_name="Adhésion TEST 2027")
        body = bureau_client.get(f"{QUALIFY_URL}?qualify=7201").data.decode()
        assert "selected" in _option_tag(body, "member")


# ---------------------------------------------------------------------------
# Qualification — assigner à un membre existant
# ---------------------------------------------------------------------------


class TestQualifyExistingUser:
    def test_membership_mounted_on_existing_account(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Membership (HELLOASSO, item/order, montant, dates) montée sur le
        compte choisi ; rôle inchangé ; item → qualified ; sort de la liste."""
        uid = _make_user(
            app,
            "claire.fontaine@exemple.fr",
            UserRole.MEMBER,
            permissions=["events"],
        )
        _make_pending(app, item_id=7201, order_id="9101")

        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={"mode": "existing", "existing_user_id": str(uid)},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        (membership,) = _memberships_for_item(app, 7201)
        assert membership.user_id == uid
        assert membership.source == MembershipSource.HELLOASSO
        assert membership.amount == Decimal("20.00")
        assert membership.started_at == ORDER_DAY
        assert membership.expires_at == EXPIRES_AT
        assert membership.helloasso_order_id == "9101"
        assert membership.is_pending is False
        # Le rôle n'est PAS modifié (le bureau qualifie).
        with app.app_context():
            user = _db.session.get(User, uid)
            assert user is not None
            assert user.role == UserRole.MEMBER
            assert sorted(user.permissions) == ["events"]
        # Audit : statut qualified, item sorti de la liste.
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.QUALIFIED
        body = bureau_client.get(QUALIFY_URL).data.decode()
        assert "Fontaine" not in body  # plus listé

    def test_role_not_modified_when_assigning_to_bureau(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Assigner sur un compte bureau ne change pas son rôle."""
        uid = _make_user(app, "bureau.existant@exemple.fr", UserRole.BUREAU)
        _make_pending(app)

        bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={"mode": "existing", "existing_user_id": str(uid)},
            follow_redirects=False,
        )

        with app.app_context():
            user = _db.session.get(User, uid)
            assert user is not None
            assert user.role == UserRole.BUREAU


# ---------------------------------------------------------------------------
# Qualification — créer un nouveau membre
# ---------------------------------------------------------------------------


_NEW_FORM = {
    "mode": "new",
    "new_first_name": "Nadia",
    "new_last_name": "Cherif",
    "new_email": "nouveau.membre@test.example",
}


class TestQualifyCreateNewMember:
    def test_create_inactive_soutien_account(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Décoché = compte EN ATTENTE : rôle soutien, permissions vides,
        mot de passe aléatoire, adhésion montée, item qualified."""
        _seed_settings(app, '["soutien"]')
        _make_pending(app, item_name="Membre de soutien TEST 2027")

        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={**_NEW_FORM, "new_role": "soutien"},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email="nouveau.membre@test.example")
            ).scalar_one()
            assert user.is_active is False
            assert user.role == UserRole.SOUTIEN
            assert user.permissions == []
            assert user.must_change_password is True
            assert user.password_hash  # mot de passe aléatoire (flux reset)
        (membership,) = _memberships_for_item(app, 7201)
        assert membership.user_id == user.id
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.QUALIFIED

    def test_create_member_role_gets_member_default_permissions(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Rôle membre créé depuis le panel → MEMBER_DEFAULT_PERMISSIONS."""
        _make_pending(app)
        bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={**_NEW_FORM, "new_role": "member"},
            follow_redirects=False,
        )
        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email="nouveau.membre@test.example")
            ).scalar_one()
            assert user.role == UserRole.MEMBER
            assert set(user.permissions) == set(MEMBER_DEFAULT_PERMISSIONS)

    def test_create_active_account_queues_activation(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Coché = compte actif : le flux d'activation existant est utilisé."""
        import app.services.activation as activation

        queued: list[object] = []
        monkeypatch.setattr(
            activation,
            "queue_activation_email",
            lambda user: queued.append(user) or True,
        )
        _make_pending(app)

        bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={**_NEW_FORM, "new_role": "member", "new_is_active": "y"},
            follow_redirects=False,
        )

        assert len(queued) == 1
        with app.app_context():
            user = _db.session.execute(
                _db.select(User).filter_by(email="nouveau.membre@test.example")
            ).scalar_one()
            assert user.is_active is True
        assert len(_memberships_for_item(app, 7201)) == 1

    def test_activation_failure_does_not_create_account(
        self,
        app: Flask,
        bureau_client: FlaskClient,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Pattern ``members.create`` : pas d'activation possible → aucun
        compte créé, l'item reste pending, flash danger."""
        import app.services.activation as activation

        monkeypatch.setattr(activation, "queue_activation_email", lambda user: False)
        _make_pending(app)

        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={**_NEW_FORM, "new_role": "member", "new_is_active": "y"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        body = response.data.decode()
        # Jinja échappe l'apostrophe (``&#39;``) — sous-chaîne sans apostrophe.
        assert "pas été créé" in body
        with app.app_context():
            assert (
                _db.session.execute(
                    _db.select(User).filter_by(email="nouveau.membre@test.example")
                ).scalar_one_or_none()
                is None
            )
        assert _memberships_for_item(app, 7201) == []
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.PENDING

    def test_duplicate_email_rejected(
        self, app: Flask, bureau_client: FlaskClient, member_user: UserInfo
    ) -> None:
        """Email déjà utilisé → refus nommé, rien n'est créé, item pending."""
        _make_pending(app)
        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={**_NEW_FORM, "new_email": "membre@test.com", "new_role": "member"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "déjà utilisée" in response.data.decode()
        with app.app_context():
            assert (
                _db.session.execute(
                    _db.select(User).filter_by(email="nouveau.membre@test.example")
                ).scalar_one_or_none()
                is None
            )
        assert _memberships_for_item(app, 7201) == []
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.PENDING

    def test_existing_mode_without_user_rejected(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Mode « existant » sans compte choisi → refus, rien créé."""
        _make_pending(app)
        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={"mode": "existing"},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert _memberships_for_item(app, 7201) == []
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.PENDING


# ---------------------------------------------------------------------------
# Écarter (dismissed) + garde anti-double-qualification
# ---------------------------------------------------------------------------


class TestDismissAndGuards:
    def test_dismiss_removes_from_list_but_keeps_row(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        _make_pending(app)
        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/dismiss",
            data={},
            follow_redirects=True,
        )
        assert response.status_code == 200
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.DISMISSED
        body = bureau_client.get(QUALIFY_URL).data.decode()
        assert "Claire" not in body

    def test_qualify_twice_does_not_duplicate_membership(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Un item déjà qualified ne peut pas remonter une seconde adhésion."""
        uid = _make_user(app, "double@exemple.fr")
        _make_pending(app, status=HelloAssoPendingStatus.QUALIFIED)
        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={"mode": "existing", "existing_user_id": str(uid)},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert _memberships_for_item(app, 7201) == []
        pending = _get_pending(app, 7201)
        assert pending is not None
        assert pending.status == HelloAssoPendingStatus.QUALIFIED

    def test_membership_dedup_by_item_id(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Garde : une Membership avec cet ``helloasso_item_id`` existe déjà
        (import synchro) → pas de doublon, flash danger."""
        uid = _make_user(app, "deja.importe@exemple.fr")
        _make_pending(app)
        with app.app_context():
            _db.session.add(
                Membership(
                    user_id=uid,
                    source=MembershipSource.HELLOASSO,
                    amount=Decimal("20.00"),
                    started_at=ORDER_DAY,
                    expires_at=EXPIRES_AT,
                    helloasso_item_id=7201,
                    helloasso_order_id="9101",
                    is_pending=False,
                )
            )
            _db.session.commit()

        response = bureau_client.post(
            f"{QUALIFY_URL}/7201/qualify",
            data={"mode": "existing", "existing_user_id": str(uid)},
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert len(_memberships_for_item(app, 7201)) == 1  # pas de doublon
