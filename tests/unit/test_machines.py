"""Unit tests for machine management — CRUD, installations, maintenance."""

from datetime import date, timedelta
from decimal import Decimal

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.center import Center, CenterStatus
from app.models.machine import Machine, MachineInstallation, MachineStatus, MaintenanceRecord
from app.models.user import MEMBER_DEFAULT_PERMISSIONS, User, UserRole
from tests.conftest import set_role_permissions

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_member_client(app: Flask, permissions: list[str] | None = None) -> FlaskClient:
    """A logged-in member client; the member role gets exactly *permissions*."""
    set_role_permissions(app, UserRole.MEMBER, permissions or [])
    with app.app_context():
        user = User(
            email="technicien@test.com",
            first_name="Tech",
            last_name="Membre",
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


def _make_machine(app: Flask, *, model: str = "Medieval Madness", status: str = "stock") -> int:
    with app.app_context():
        m = Machine(model=model, manufacturer="Williams", status=status)
        _db.session.add(m)
        _db.session.commit()
        return m.id


def _make_center(app: Flask, *, name: str = "CHU Nord", city: str = "Paris") -> int:
    with app.app_context():
        c = Center(name=name, city=city, zip_code="75001", status=CenterStatus.ACTIVE)
        _db.session.add(c)
        _db.session.commit()
        return c.id


def _install(app: Flask, machine_id: int, center_id: int) -> int:
    with app.app_context():
        inst = MachineInstallation(
            machine_id=machine_id,
            center_id=center_id,
            installed_at=date.today() - timedelta(days=10),
        )
        machine = _db.session.get(Machine, machine_id)
        assert machine is not None
        machine.status = MachineStatus.INSTALLED
        _db.session.add(inst)
        _db.session.commit()
        return inst.id


# ---------------------------------------------------------------------------
# Machine CRUD
# ---------------------------------------------------------------------------


class TestMachineCreate:
    def test_bureau_can_create_machine(self, app: Flask, bureau_client: FlaskClient) -> None:
        response = bureau_client.post(
            "/machines/new",
            data={
                "model": "Twilight Zone",
                "manufacturer": "Williams",
                "serial_number": "TZ-001",
                "year": "1993",
                "status": "stock",
                "notes": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            m = _db.session.execute(
                _db.select(Machine).filter_by(serial_number="TZ-001")
            ).scalar_one_or_none()
            assert m is not None
            assert m.model == "Twilight Zone"
            assert m.status == MachineStatus.STOCK

    def test_member_cannot_create_machine(self, auth_client: FlaskClient) -> None:
        response = auth_client.get("/machines/new")
        assert response.status_code == 403

    def test_duplicate_serial_number_rejected(self, app: Flask, bureau_client: FlaskClient) -> None:
        _make_machine(app, model="Attack From Mars")
        with app.app_context():
            m = _db.session.execute(_db.select(Machine)).scalar_one()
            serial = "AFM-001"
            m.serial_number = serial
            _db.session.commit()

        response = bureau_client.post(
            "/machines/new",
            data={
                "model": "Another Machine",
                "manufacturer": "Williams",
                "serial_number": "AFM-001",
                "year": "",
                "status": "stock",
                "notes": "",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "déjà enregistré" in response.data.decode()


class TestMachineList:
    def test_member_can_view_machine_list(self, auth_client: FlaskClient) -> None:
        response = auth_client.get("/machines/")
        assert response.status_code == 200

    def test_machine_list_shows_machine_name(self, app: Flask, auth_client: FlaskClient) -> None:
        _make_machine(app, model="Addams Family")
        response = auth_client.get("/machines/")
        assert "Addams Family" in response.data.decode()


# ---------------------------------------------------------------------------
# Installation lifecycle
# ---------------------------------------------------------------------------


class TestMachineInstallation:
    def test_bureau_can_install_machine_at_center(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid = _make_machine(app)
        cid = _make_center(app)

        response = bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            inst = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one_or_none()
            assert inst is not None
            assert inst.center_id == cid
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.INSTALLED

    def test_moving_installed_machine_moves_directly(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Installing an already-installed machine at another location moves it
        directly: the current installation is closed and the new one opens."""
        mid = _make_machine(app)
        cid = _make_center(app)
        cid2 = _make_center(app, name="Clinique Sud")
        _install(app, mid, cid)

        response = bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid2),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200

        with app.app_context():
            active = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one_or_none()
            # Exactly one active installation, now at the new center.
            assert active is not None
            assert active.center_id == cid2
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.INSTALLED

    def test_install_saves_web_link(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _make_machine(app)
        cid = _make_center(app)

        bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
                "web_link": "https://blog.asso.example.org/inauguration-chu-nord",
            },
        )

        with app.app_context():
            inst = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one()
            assert inst.web_link == "https://blog.asso.example.org/inauguration-chu-nord"

    def test_install_same_location_updates_web_link(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Re-submitting the pre-filled (machine, center) pair from the center
        page updates the installation's web link instead of failing."""
        mid = _make_machine(app)
        cid = _make_center(app)
        _install(app, mid, cid)

        response = bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
                "web_link": "https://blog.asso.example.org/inauguration-chu-nord",
            },
            follow_redirects=True,
        )
        assert response.status_code == 200
        assert "lien web mis à jour" in response.data.decode()

        with app.app_context():
            inst = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one()
            assert inst.web_link == "https://blog.asso.example.org/inauguration-chu-nord"

    def test_install_credits_selected_volunteers(
        self, app: Flask, bureau_client: FlaskClient, member_user, bureau_user
    ) -> None:
        from app.models.volunteer_credit import VolunteerCredit

        mid = _make_machine(app)
        cid = _make_center(app)

        bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
                "volunteer_ids": [str(member_user.id), str(bureau_user.id)],
                "hours": "1.5",
            },
        )
        with app.app_context():
            credits = _db.session.execute(_db.select(VolunteerCredit)).scalars().all()
            assert len(credits) == 2
            assert {c.user_id for c in credits} == {member_user.id, bureau_user.id}
            assert all(float(c.hours) == 1.5 for c in credits)
            inst = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one()
            assert all(c.machine_installation_id == inst.id for c in credits)

    def test_install_without_hours_credits_nothing(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        from app.models.volunteer_credit import VolunteerCredit

        mid = _make_machine(app)
        cid = _make_center(app)
        bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
            },
        )
        with app.app_context():
            assert _db.session.execute(_db.select(VolunteerCredit)).scalars().all() == []

    def test_bureau_can_remove_installation(self, app: Flask, bureau_client: FlaskClient) -> None:
        mid = _make_machine(app)
        cid = _make_center(app)
        inst_id = _install(app, mid, cid)
        removal_date = date.today()

        response = bureau_client.post(
            f"/machines/{mid}/installations/{inst_id}/remove",
            data={"removed_at": removal_date.strftime("%Y-%m-%d")},
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            inst = _db.session.get(MachineInstallation, inst_id)
            assert inst is not None
            assert inst.removed_at == removal_date
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.STOCK

    def test_machine_can_be_reinstalled_after_removal(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """After removing a machine it can be installed at another center."""
        mid = _make_machine(app)
        cid = _make_center(app)
        cid2 = _make_center(app, name="EHPAD Est")
        inst_id = _install(app, mid, cid)

        # Remove from first center
        bureau_client.post(
            f"/machines/{mid}/installations/{inst_id}/remove",
            data={"removed_at": date.today().strftime("%Y-%m-%d")},
        )

        # Install at second center
        response = bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid2),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            active = _db.session.execute(
                _db.select(MachineInstallation).where(
                    MachineInstallation.machine_id == mid,
                    MachineInstallation.removed_at.is_(None),
                )
            ).scalar_one_or_none()
            assert active is not None
            assert active.center_id == cid2


# ---------------------------------------------------------------------------
# Maintenance cost tracking
# ---------------------------------------------------------------------------


class TestMaintenanceRecords:
    def test_bureau_can_add_maintenance_record(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        mid = _make_machine(app)

        response = bureau_client.post(
            f"/machines/{mid}/maintenance",
            data={
                "date": date.today().strftime("%Y-%m-%d"),
                "description": "Remplacement du flipper gauche",
                "cost": "45.00",
                "maintainer_name": "Jean Dupont",
                "source_task_id": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            record = _db.session.execute(
                _db.select(MaintenanceRecord).where(MaintenanceRecord.machine_id == mid)
            ).scalar_one_or_none()
            assert record is not None
            assert record.cost == Decimal("45.00")
            assert record.description == "Remplacement du flipper gauche"

    def test_maintenance_cost_totals_correctly(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Multiple maintenance records sum to the correct total."""
        mid = _make_machine(app)

        for cost in ("20.00", "35.50", "10.00"):
            bureau_client.post(
                f"/machines/{mid}/maintenance",
                data={
                    "date": date.today().strftime("%Y-%m-%d"),
                    "description": "Réparation",
                    "cost": cost,
                    "maintainer_name": "Intervenant",
                    "source_task_id": "",
                },
            )

        with app.app_context():
            records = _db.session.scalars(
                _db.select(MaintenanceRecord).where(MaintenanceRecord.machine_id == mid)
            ).all()
            total = sum(r.cost for r in records if r.cost)
            assert total == Decimal("65.50")

    def test_member_cannot_add_maintenance(self, app: Flask, auth_client: FlaskClient) -> None:
        mid = _make_machine(app)
        set_role_permissions(app, UserRole.MEMBER, set(MEMBER_DEFAULT_PERMISSIONS) - {"machines"})
        response = auth_client.post(
            f"/machines/{mid}/maintenance",
            data={
                "date": date.today().strftime("%Y-%m-%d"),
                "description": "test",
                "cost": "",
                "maintainer_name": "test",
                "source_task_id": "",
            },
        )
        assert response.status_code == 403

    def test_member_with_machines_permission_can_add_maintenance(self, app: Flask) -> None:
        """A member holding the MACHINES permission can open a breakdown record."""
        mid = _make_machine(app)
        tech_client = _make_member_client(app, permissions=["machines"])
        response = tech_client.post(
            f"/machines/{mid}/maintenance",
            data={
                "date": date.today().strftime("%Y-%m-%d"),
                "description": "Flipper qui clignote",
                "cost": "12.50",
                "maintainer_name": "Tech Membre",
                "source_task_id": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            record = _db.session.execute(
                _db.select(MaintenanceRecord).where(MaintenanceRecord.machine_id == mid)
            ).scalar_one_or_none()
            assert record is not None
            assert record.status.value == "open"
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.MAINTENANCE

    def test_member_with_machines_permission_can_resolve_maintenance(self, app: Flask) -> None:
        """A member holding the MACHINES permission can resolve a breakdown."""
        mid = _make_machine(app)
        with app.app_context():
            record = MaintenanceRecord(
                machine_id=mid,
                date=date.today(),
                description="Panne",
                maintainer_name="Test",
            )
            _db.session.add(record)
            _db.session.commit()
            rid = record.id

        tech_client = _make_member_client(app, permissions=["machines"])
        response = tech_client.post(
            f"/machines/{mid}/maintenance/{rid}/resolve",
            data={
                "resolved_at": date.today().strftime("%Y-%m-%d"),
                "resolution_comment": "Carte mère remplacée",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}
        with app.app_context():
            record = _db.session.get(MaintenanceRecord, rid)
            assert record is not None
            assert record.status.value == "resolved"
            assert record.resolution_comment == "Carte mère remplacée"


class TestCenterStatusOnRemoval:
    def test_removal_does_not_inactivate_center_by_default(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Retrieving a machine no longer flips the center to INACTIVE implicitly."""
        mid = _make_machine(app)
        cid = _make_center(app)
        inst_id = _install(app, mid, cid)

        bureau_client.post(
            f"/machines/{mid}/installations/{inst_id}/remove",
            data={"removed_at": date.today().strftime("%Y-%m-%d")},
        )

        with app.app_context():
            center = _db.session.get(Center, cid)
            assert center is not None
            assert center.status == CenterStatus.ACTIVE

    def test_removal_can_explicitly_inactivate_center(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """The explicit mark_center_inactive checkbox flips the center to INACTIVE."""
        mid = _make_machine(app)
        cid = _make_center(app)
        inst_id = _install(app, mid, cid)

        bureau_client.post(
            f"/machines/{mid}/installations/{inst_id}/remove",
            data={
                "removed_at": date.today().strftime("%Y-%m-%d"),
                "mark_center_inactive": "y",
            },
        )

        with app.app_context():
            center = _db.session.get(Center, cid)
            assert center is not None
            assert center.status == CenterStatus.INACTIVE

    def test_reinstall_at_inactive_center_reactivates_it(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """A machine can be (re)installed at an INACTIVE center, reactivating it."""
        mid = _make_machine(app)
        cid = _make_center(app)
        with app.app_context():
            center = _db.session.get(Center, cid)
            assert center is not None
            center.status = CenterStatus.INACTIVE
            _db.session.commit()

        response = bureau_client.post(
            f"/machines/{mid}/install",
            data={
                "center_id": str(cid),
                "installed_at": date.today().strftime("%Y-%m-%d"),
                "notes": "",
            },
            follow_redirects=False,
        )
        assert response.status_code in {301, 302}

        with app.app_context():
            center = _db.session.get(Center, cid)
            assert center is not None
            assert center.status == CenterStatus.ACTIVE
            machine = _db.session.get(Machine, mid)
            assert machine is not None
            assert machine.status == MachineStatus.INSTALLED
