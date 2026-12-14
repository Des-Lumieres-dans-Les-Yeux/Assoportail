"""Unit tests — annulation du dernier transfert de machine (spec 2026-12-11).

Couvre : propriété ``Machine.last_transfer`` (MD-1/MD-6), route POST
``machines.cancel_transfer`` (MD-2/MD-4), crédits bénévoles (R4), refus sans
transfert annulable, bouton + modale de confirmation sur detail.html (MD-5/R3).
Zéro réseau sortant.
"""

from datetime import date
from decimal import Decimal

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.center import Center, CenterStatus
from app.models.machine import Machine, MachineInstallation, MachineStatus
from app.models.user import MEMBER_DEFAULT_PERMISSIONS, User, UserRole
from app.models.volunteer_credit import VolunteerCredit, VolunteerCreditSource
from tests.conftest import set_role_permissions

# ---------------------------------------------------------------------------
# Helpers (même pattern que tests/unit/test_machines.py)
# ---------------------------------------------------------------------------


def _make_member_client(app: Flask, permissions: list[str] | None = None) -> FlaskClient:
    """A logged-in member client; the member role gets exactly *permissions*."""
    set_role_permissions(app, UserRole.MEMBER, permissions or [])
    with app.app_context():
        user = User(
            email="tech-cancel-transfer@test.com",
            first_name="Tech",
            last_name="Cancel",
            role=UserRole.MEMBER,
            is_active=True,
            must_change_password=False,
        )
        user.set_password("motdepasse123")
        _db.session.add(user)
        _db.session.commit()
        uid = user.id
        _db.session.remove()
    c = app.test_client()
    with c.session_transaction() as sess:
        sess["_user_id"] = str(uid)
        sess["_fresh"] = True
    return c


def _machine_id(app: Flask, *, status: MachineStatus = MachineStatus.INSTALLED) -> int:
    with app.app_context():
        m = Machine(model="Medieval Madness", manufacturer="Williams", status=status)
        _db.session.add(m)
        _db.session.commit()
        return m.id


def _center_id(app: Flask, *, name: str, city: str) -> int:
    with app.app_context():
        c = Center(name=name, city=city, zip_code="67000", status=CenterStatus.ACTIVE)
        _db.session.add(c)
        _db.session.commit()
        return c.id


def _installation(
    app: Flask,
    machine_id: int,
    *,
    center_id: int | None = None,
    installed_at: date,
    removed_at: date | None = None,
) -> int:
    with app.app_context():
        inst = MachineInstallation(
            machine_id=machine_id,
            center_id=center_id,
            installed_at=installed_at,
            removed_at=removed_at,
        )
        _db.session.add(inst)
        _db.session.commit()
        return inst.id


def _cancellable_transfer(app: Flask) -> tuple[int, int, int]:
    """Machine déplacée du « Centre Bêta » (2024) vers le « Centre Alpha » (2026).

    Dates vieilles volontairement : MD-1 n'a aucune fenêtre — le transfert est
    annulable quand la signature du move tient, quelle que soit la date.
    Retourne (machine_id, installation active A, installation précédente B).
    """
    mid = _machine_id(app)
    beta = _center_id(app, name="Centre Bêta", city="Illkirch")
    alpha = _center_id(app, name="Centre Alpha", city="Strasbourg")
    b_id = _installation(
        app,
        mid,
        center_id=beta,
        installed_at=date(2024, 3, 1),
        removed_at=date(2026, 3, 1),
    )
    a_id = _installation(app, mid, center_id=alpha, installed_at=date(2026, 3, 1))
    return mid, a_id, b_id


# ---------------------------------------------------------------------------
# R1 — Propriété Machine.last_transfer (MD-1 / MD-6)
# ---------------------------------------------------------------------------


class TestLastTransfer:
    def test_move_returns_active_then_previous(self, app: Flask) -> None:
        """Tuple (A, B) après un move — y compris ancien (MD-1, pas de fenêtre)."""
        mid, a_id, b_id = _cancellable_transfer(app)
        with app.app_context():
            transfer = _db.session.get(Machine, mid).last_transfer
        assert transfer is not None
        active, previous = transfer
        assert active.id == a_id
        assert previous.id == b_id
        # Signature MD-1 : B a été refermée à la date d'installation de A.
        assert previous.removed_at == active.installed_at

    def test_first_installation_returns_none(self, app: Flask) -> None:
        mid = _machine_id(app)
        cid = _center_id(app, name="Centre Seul", city="Paris")
        _installation(app, mid, center_id=cid, installed_at=date(2026, 3, 1))
        with app.app_context():
            assert _db.session.get(Machine, mid).last_transfer is None

    def test_machine_in_stock_returns_none(self, app: Flask) -> None:
        """Pas d'installation active → rien à annuler (MD-1)."""
        mid = _machine_id(app, status=MachineStatus.STOCK)
        cid = _center_id(app, name="Centre Passé", city="Lyon")
        _installation(
            app,
            mid,
            center_id=cid,
            installed_at=date(2024, 1, 1),
            removed_at=date(2026, 1, 1),
        )
        with app.app_context():
            assert _db.session.get(Machine, mid).last_transfer is None

    def test_missing_signature_returns_none(self, app: Flask) -> None:
        """B.removed_at ≠ A.installed_at (retrait puis réinstallation plus tard) :
        pas une signature de move → non annulable."""
        mid = _machine_id(app)
        cid = _center_id(app, name="Centre Ancien", city="Nancy")
        cid2 = _center_id(app, name="Centre Nouveau", city="Metz")
        _installation(
            app,
            mid,
            center_id=cid,
            installed_at=date(2024, 1, 1),
            removed_at=date(2025, 6, 15),
        )
        _installation(app, mid, center_id=cid2, installed_at=date(2026, 3, 1))
        with app.app_context():
            assert _db.session.get(Machine, mid).last_transfer is None

    def test_only_last_move_is_cancellable(self, app: Flask) -> None:
        """Deux moves successifs : seul le dernier (A, B) est retourné."""
        mid = _machine_id(app)
        c1 = _center_id(app, name="Centre Un", city="Lille")
        c2 = _center_id(app, name="Centre Deux", city="Rouen")
        c3 = _center_id(app, name="Centre Trois", city="Tours")
        _installation(
            app,
            mid,
            center_id=c1,
            installed_at=date(2024, 1, 1),
            removed_at=date(2025, 1, 1),
        )
        b_id = _installation(
            app,
            mid,
            center_id=c2,
            installed_at=date(2025, 1, 1),
            removed_at=date(2026, 3, 1),
        )
        a_id = _installation(app, mid, center_id=c3, installed_at=date(2026, 3, 1))
        with app.app_context():
            transfer = _db.session.get(Machine, mid).last_transfer
        assert transfer is not None
        active, previous = transfer
        assert active.id == a_id
        assert previous.id == b_id


# ---------------------------------------------------------------------------
# R2 — Route POST machines.cancel_transfer (MD-2)
# ---------------------------------------------------------------------------


class TestCancelTransferRoute:
    def test_bureau_cancels_move(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid, a_id, b_id = _cancellable_transfer(app)
        response = bureau_client.post(f"/machines/{mid}/cancel-transfer", follow_redirects=True)
        assert response.status_code == 200
        body = response.data.decode()
        assert "Transfert annulé" in body
        assert "Centre Bêta" in body  # le flash nomme le lieu de B (MD-2)

        with app.app_context():
            assert (
                _db.session.execute(
                    _db.select(MachineInstallation).where(MachineInstallation.id == a_id)
                ).scalar_one_or_none()
                is None
            )  # A supprimée
            b = _db.session.get(MachineInstallation, b_id)
            assert b is not None
            assert b.removed_at is None  # B réouverte
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.INSTALLED
            assert machine.current_installation is not None
            assert machine.current_installation.id == b_id

    def test_maintenance_machine_keeps_status(self, app: Flask, bureau_client: FlaskClient) -> None:
        """MD-7 : machine en maintenance avec transfert annulable — bouton
        affiché, l'annulation ne reporte que le lieu, statut inchangé."""
        mid, a_id, b_id = _cancellable_transfer(app)
        with app.app_context():
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            machine.status = MachineStatus.MAINTENANCE
            _db.session.commit()

        body = bureau_client.get(f"/machines/{mid}").data.decode()
        assert "Annuler le dernier transfert" in body  # can_move + last_transfer

        response = bureau_client.post(f"/machines/{mid}/cancel-transfer", follow_redirects=True)
        assert response.status_code == 200
        assert "Transfert annulé" in response.data.decode()  # flash succès

        with app.app_context():
            assert (
                _db.session.execute(
                    _db.select(MachineInstallation).where(MachineInstallation.id == a_id)
                ).scalar_one_or_none()
                is None
            )  # A supprimée
            b = _db.session.get(MachineInstallation, b_id)
            assert b is not None
            assert b.removed_at is None  # B réouverte
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.MAINTENANCE  # MD-7 : statut intact

    def test_cancel_removes_only_cancelled_transfer_credits(
        self, app: Flask, bureau_client: FlaskClient, member_user, bureau_user
    ) -> None:
        """R4 : crédits de A supprimés ; ceux de B et d'une installation plus
        ancienne intacts."""
        mid, a_id, b_id = _cancellable_transfer(app)
        c0 = _center_id(app, name="Centre Très Ancien", city="Reims")
        b0_id = _installation(
            app,
            mid,
            center_id=c0,
            installed_at=date(2023, 1, 1),
            removed_at=date(2024, 3, 1),
        )
        with app.app_context():
            for user_id, inst_id, hours in (
                (member_user.id, a_id, Decimal("1.5")),
                (bureau_user.id, a_id, Decimal("1.5")),
                (member_user.id, b_id, Decimal("2.0")),
                (bureau_user.id, b0_id, Decimal("0.5")),
            ):
                _db.session.add(
                    VolunteerCredit(
                        user_id=user_id,
                        hours=hours,
                        source=VolunteerCreditSource.MACHINE_INSTALLATION,
                        machine_installation_id=inst_id,
                    )
                )
            _db.session.commit()

        bureau_client.post(f"/machines/{mid}/cancel-transfer")

        with app.app_context():
            remaining = _db.session.execute(_db.select(VolunteerCredit)).scalars().all()
            assert len(remaining) == 2
            assert all(c.machine_installation_id != a_id for c in remaining)
            b_credit = next(c for c in remaining if c.machine_installation_id == b_id)
            assert float(b_credit.hours) == 2.0
            b0_credit = next(c for c in remaining if c.machine_installation_id == b0_id)
            assert float(b0_credit.hours) == 0.5


# ---------------------------------------------------------------------------
# MD-4 — Droits identiques à install()
# ---------------------------------------------------------------------------


class TestCancelTransferPermissions:
    def test_plain_member_is_forbidden(self, app: Flask, auth_client: FlaskClient) -> None:
        """Membre dont le rôle n'a ni « machines » ni « centres »."""
        mid, _, _ = _cancellable_transfer(app)
        set_role_permissions(
            app, UserRole.MEMBER, set(MEMBER_DEFAULT_PERMISSIONS) - {"machines", "centers"}
        )
        response = auth_client.post(f"/machines/{mid}/cancel-transfer")
        assert response.status_code == 403

    def test_anonymous_is_redirected_to_login(self, app: Flask, client: FlaskClient) -> None:
        mid, _, _ = _cancellable_transfer(app)
        response = client.post(f"/machines/{mid}/cancel-transfer")
        assert response.status_code == 302
        assert "/auth/login" in response.headers["Location"]

    def test_machines_permission_alone_is_accepted(self, app: Flask) -> None:
        mid, _, b_id = _cancellable_transfer(app)
        c = _make_member_client(app, permissions=["machines"])
        response = c.post(f"/machines/{mid}/cancel-transfer")
        assert response.status_code in {301, 302}
        with app.app_context():
            b = _db.session.get(MachineInstallation, b_id)
            assert b is not None
            assert b.removed_at is None

    def test_centers_permission_alone_is_accepted(self, app: Flask) -> None:
        """La valeur d'enum est « centers » (UserPermission.CENTERS)."""
        mid, _, b_id = _cancellable_transfer(app)
        c = _make_member_client(app, permissions=["centers"])
        response = c.post(f"/machines/{mid}/cancel-transfer")
        assert response.status_code in {301, 302}
        with app.app_context():
            b = _db.session.get(MachineInstallation, b_id)
            assert b is not None
            assert b.removed_at is None


# ---------------------------------------------------------------------------
# R2 — Refus sans transfert annulable
# ---------------------------------------------------------------------------


class TestCancelTransferRefusal:
    def test_first_installation_refused_with_warning(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid = _machine_id(app)
        cid = _center_id(app, name="Centre Début", city="Tours")
        a_id = _installation(app, mid, center_id=cid, installed_at=date(2026, 3, 1))

        response = bureau_client.post(f"/machines/{mid}/cancel-transfer", follow_redirects=True)
        assert response.status_code == 200
        assert "Aucun transfert à annuler." in response.data.decode()

        with app.app_context():
            inst = _db.session.get(MachineInstallation, a_id)
            assert inst is not None
            assert inst.removed_at is None  # état DB inchangé
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.INSTALLED

    def test_machine_in_stock_refused(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _machine_id(app, status=MachineStatus.STOCK)
        cid = _center_id(app, name="Centre Ancien Rouen", city="Rouen")
        b_id = _installation(
            app,
            mid,
            center_id=cid,
            installed_at=date(2024, 1, 1),
            removed_at=date(2026, 1, 1),
        )

        response = bureau_client.post(f"/machines/{mid}/cancel-transfer", follow_redirects=True)
        assert response.status_code == 200
        assert "Aucun transfert à annuler." in response.data.decode()

        with app.app_context():
            b = _db.session.get(MachineInstallation, b_id)
            assert b is not None
            assert b.removed_at == date(2026, 1, 1)  # toujours refermée


# ---------------------------------------------------------------------------
# R3 / MD-5 — Gabarit detail.html : bouton + modale de confirmation
# ---------------------------------------------------------------------------


class TestCancelTransferTemplate:
    def test_button_present_when_cancellable(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid, _, _ = _cancellable_transfer(app)
        body = bureau_client.get(f"/machines/{mid}").data.decode()
        assert "Annuler le dernier transfert" in body
        assert 'class="btn btn-outline-danger btn-sm"' in body
        assert "bi-arrow-counterclockwise" in body

    def test_button_absent_without_cancellable_transfer(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid = _machine_id(app)
        cid = _center_id(app, name="Centre Simple", city="Nice")
        _installation(app, mid, center_id=cid, installed_at=date(2026, 3, 1))
        body = bureau_client.get(f"/machines/{mid}").data.decode()
        assert "Annuler le dernier transfert" not in body

    def test_button_absent_without_move_permission(
        self, app: Flask, auth_client: FlaskClient
    ) -> None:
        """Sans « machines » ni « centres », la fiche elle-même est refusée
        (droits par rôle) : le bouton n'est jamais affiché."""
        mid, _, _ = _cancellable_transfer(app)
        set_role_permissions(
            app, UserRole.MEMBER, set(MEMBER_DEFAULT_PERMISSIONS) - {"machines", "centers"}
        )
        response = auth_client.get(f"/machines/{mid}")
        assert response.status_code == 403
        assert "Annuler le dernier transfert" not in response.data.decode()

    def test_modal_names_machine_and_previous_location(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid, _, _ = _cancellable_transfer(app)
        body = bureau_client.get(f"/machines/{mid}").data.decode()
        assert "Annuler le dernier transfert ?" in body  # titre de la modale
        assert "Medieval Madness" in body  # display_name de la machine
        assert "Centre Bêta" in body  # lieu précédent (location_label de B)
        assert "installée depuis le 01/03/2024" in body  # installed_at de B
        assert "Confirmer l'annulation" in body
        assert f"/machines/{mid}/cancel-transfer" in body  # action du formulaire POST
        assert 'name="csrf_token"' in body
