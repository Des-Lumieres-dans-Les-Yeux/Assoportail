"""W4 — alignement des modèles ORM sur la base : FK ON DELETE SET NULL.

Liste blanche extraite de ``migrations/versions/0001_squash.py`` (la base
gagne sur les modèles). Deux niveaux de vérification :

- métadonnées : les FK que la migration nomme explicitement portent le même
  nom dans le modèle (sinon l'autogenerate Alembic produit des diffs fantômes) ;
- base réelle (schéma de test construit depuis les modèles par le conftest) :
  la suppression du parent met la FK de l'enfant à NULL — la ligne enfant survit.

Assertions pures : aucun assert en code de production.
"""

from datetime import UTC, date, datetime

import pytest
from flask import Flask
from sqlalchemy import delete as sa_delete
from sqlalchemy.schema import ForeignKeyConstraint

from app.extensions import db as _db
from app.models.email import InboundEmail
from app.models.event import Event
from app.models.machine import Machine, MaintenanceRecord, MaintenanceStatus
from app.models.task import Task
from app.models.user import User
from tests.conftest import UserInfo

# ---------------------------------------------------------------------------
# Métadonnées : les noms imposés par la migration 0001_squash.py
# ---------------------------------------------------------------------------

# (table, colonne, nom) — FK nommées explicitement dans 0001_squash.py.
NAMED_FKS: list[tuple[str, str, str]] = [
    ("centers", "convention_document_id", "fk_centers_convention_document_id"),
    ("inbound_emails", "generated_task_id", "fk_inbound_emails_generated_task_id"),
    ("tasks", "machine_id", "fk_tasks_machine_id"),
    ("tasks", "source_event_id", "fk_tasks_source_event_id"),
    ("maintenance_records", "center_id", "fk_maintenance_records_center_id"),
    ("maintenance_records", "resolved_by_id", "fk_maintenance_records_resolved_by_id"),
]


@pytest.mark.parametrize("table,column,expected", NAMED_FKS)
def test_named_fk_carries_migration_name(table: str, column: str, expected: str) -> None:
    """Une FK nommée dans la migration porte le même nom dans le modèle."""
    fks: list[ForeignKeyConstraint] = [
        c
        for c in _db.metadata.tables[table].constraints
        if isinstance(c, ForeignKeyConstraint) and column in c.column_keys
    ]
    assert len(fks) == 1
    assert fks[0].name == expected


# ---------------------------------------------------------------------------
# Base réelle : SET NULL vérifié en supprimant le parent
# ---------------------------------------------------------------------------


def test_delete_assigned_user_nulls_task_assignment(
    app: Flask, member_user: UserInfo, bureau_user: UserInfo
) -> None:
    """tasks.assigned_to_id : supprimer l'assigné ne supprime pas la tâche."""
    with app.app_context():
        task = Task(
            title="Réparer le flipper",
            created_by_id=bureau_user.id,
            assigned_to_id=member_user.id,
        )
        _db.session.add(task)
        _db.session.commit()
        task_id = task.id

        # DELETE SQL pur : on teste la FK de la base, pas les cascades ORM.
        _db.session.execute(sa_delete(User).where(User.id == member_user.id))
        _db.session.commit()
        _db.session.expire_all()

        survivor = _db.session.get(Task, task_id)
        assert survivor is not None
        assert survivor.assigned_to_id is None


def test_delete_event_nulls_inbound_email_event(app: Flask, bureau_user: UserInfo) -> None:
    """inbound_emails.event_id : supprimer l'événement ne supprime pas l'email."""
    with app.app_context():
        event = Event(
            title="Repas de fin d'année",
            event_date=datetime(2027, 1, 15, 20, 0, tzinfo=UTC),
            created_by_id=bureau_user.id,
        )
        _db.session.add(event)
        _db.session.commit()

        email = InboundEmail(
            gmail_message_id="msg-w4-evenement@test.local",
            subject="Réservation de salle",
            sender="mairie@test.local",
            recipients="asso@test.local",
            received_at=datetime(2027, 1, 2, 9, 0, tzinfo=UTC),
            event_id=event.id,
        )
        _db.session.add(email)
        _db.session.commit()
        email_id = email.id

        _db.session.execute(sa_delete(Event).where(Event.id == event.id))
        _db.session.commit()
        _db.session.expire_all()

        survivor = _db.session.get(InboundEmail, email_id)
        assert survivor is not None
        assert survivor.event_id is None


def test_delete_user_nulls_maintenance_record_authors(app: Flask, member_user: UserInfo) -> None:
    """maintenance_records : supprimer le mainteneur ne supprime pas le record."""
    with app.app_context():
        machine = Machine(model="Pinbot", manufacturer="Williams")
        _db.session.add(machine)
        _db.session.commit()

        record = MaintenanceRecord(
            machine_id=machine.id,
            date=date(2026, 11, 20),
            description="Remplacement des ressorts",
            maintainer_name="Mario",
            maintainer_user_id=member_user.id,
            status=MaintenanceStatus.RESOLVED,
            resolved_at=date(2026, 11, 21),
            resolved_by_id=member_user.id,
        )
        _db.session.add(record)
        _db.session.commit()
        record_id = record.id

        _db.session.execute(sa_delete(User).where(User.id == member_user.id))
        _db.session.commit()
        _db.session.expire_all()

        survivor = _db.session.get(MaintenanceRecord, record_id)
        assert survivor is not None
        assert survivor.maintainer_user_id is None
        assert survivor.resolved_by_id is None
