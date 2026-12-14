"""Noms de stockage uniques : deux fichiers homonymes déposés le même jour.

Les téléphones nomment souvent leurs photos « image.jpg » : deux dépôts
homonymes le même jour heurtaient la contrainte d'unicité de
``documents.stored_filename`` (erreur 500, fichier perdu). Chaque nom de
stockage porte désormais un suffixe aléatoire. Données 100 % fictives ;
aucun appel réseau.
"""

from __future__ import annotations

import io
import os
import secrets
from datetime import UTC, datetime

from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.center import Center
from app.models.document import Document
from app.models.event import Event, EventVolunteer
from tests.conftest import UserInfo


def _png(marker: bytes) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + marker * 8


def _stored_contents(app: Flask) -> dict[str, bytes]:
    with app.app_context():
        out = {}
        for doc in _db.session.scalars(_db.select(Document)).all():
            path = os.path.join(app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
            with open(path, "rb") as fh:
                out[doc.stored_filename] = fh.read()
        return out


def test_two_volunteers_upload_same_filename_same_day(
    app: Flask, client: FlaskClient, bureau_user: UserInfo
) -> None:
    with app.app_context():
        app.config["GOOGLE_SHARED_DRIVE_ID"] = ""
        event = Event(
            title="Homonymes",
            event_date=datetime.now(UTC),
            created_by_id=bureau_user.id,
            volunteer_token=secrets.token_urlsafe(8),
        )
        _db.session.add(event)
        _db.session.flush()
        for token, email in (("tok-a", "a@test.com"), ("tok-b", "b@test.com")):
            _db.session.add(
                EventVolunteer(
                    event_id=event.id,
                    name=email,
                    email=email,
                    personal_token=token,
                    confirmed=True,
                )
            )
        _db.session.commit()

    for token, marker in (("tok-a", b"PHOTO-A"), ("tok-b", b"PHOTO-B")):
        resp = client.post(
            f"/events/volunteer/portal/{token}/upload",
            data={"file": (io.BytesIO(_png(marker)), "image.png")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 302

    contents = _stored_contents(app)
    assert len(contents) == 2
    assert {c[8:15] for c in contents.values()} == {b"PHOTO-A", b"PHOTO-B"}


def test_same_center_photo_uploaded_twice(app: Flask, bureau_client: FlaskClient) -> None:
    with app.app_context():
        app.config["GOOGLE_SHARED_DRIVE_ID"] = ""
        center = Center(name="Centre fictif", city="Strasbourg", zip_code="67000")
        _db.session.add(center)
        _db.session.commit()
        center_id = center.id

    for marker in (b"PHOTO-1", b"PHOTO-2"):
        resp = bureau_client.post(
            f"/centers/{center_id}/photos",
            data={"file": (io.BytesIO(_png(marker)), "image.png")},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 302

    contents = _stored_contents(app)
    assert len(contents) == 2
    assert {c[8:15] for c in contents.values()} == {b"PHOTO-1", b"PHOTO-2"}
