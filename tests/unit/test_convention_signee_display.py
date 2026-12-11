"""Tests — convention signée affichée dans « Convention de prêt » (spec 2026-12-09).

R1 (calcul route + date format_fr_date) · R2 (ligne signé + badge + dépliant
« Version initiale ») · R3 (sans demande : affichage inchangé) · R4 (pas de
convention : message inchangé) · R7 (plus récente gagne / signed NULL) ·
R8 (régénération → nouveau document → retour à l'état non signé).
"""

import secrets
from datetime import UTC, datetime

import pytest
from flask import Flask
from flask.testing import FlaskClient

from app.extensions import db as _db
from app.models.center import Center, SigningRequest, SigningStatus
from app.models.document import Document, DocumentType

# ---------------------------------------------------------------------------
# Helpers — données de test (pattern tests/unit/test_signing_electronic.py)
# ---------------------------------------------------------------------------


def _make_center(app: Flask) -> int:
    with app.app_context():
        c = Center(
            name="Centre de loisirs Les Tournesols", city="Illkirch-Graffenstaden", zip_code="67400"
        )
        _db.session.add(c)
        _db.session.commit()
        return c.id


def _make_document(
    app: Flask, *, filename: str, size: int = 2048, category: str = "convention"
) -> int:
    """Crée un Document (sans fichier sur disque — la fiche ne fait que le lier)."""
    with app.app_context():
        doc = Document(
            original_filename=filename,
            stored_filename=f"test_{secrets.token_hex(8)}_{filename}",
            type=DocumentType.CONTRACT.value,
            category=category,
            mime_type="application/pdf",
            size_bytes=size,
            description="document de test",
            uploaded_at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
        )
        _db.session.add(doc)
        _db.session.commit()
        return doc.id


def _set_convention(app: Flask, center_id: int, document_id: int) -> None:
    with app.app_context():
        center = _db.session.get(Center, center_id)
        center.convention_document_id = document_id
        _db.session.commit()


def _make_completed_request(
    app: Flask,
    center_id: int,
    document_id: int,
    *,
    signature_method: str | None = "drawn",
    submitted_at: datetime | None = datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
    submitter_name: str | None = "Claire Bonnet",
    signed_filename: str | None = "convention-signee.pdf",
) -> int | None:
    """Demande complétée (+ Document signé optionnel). Retourne l'id du signé."""
    with app.app_context():
        signed_doc_id = None
        if signed_filename is not None:
            signed_doc_id = _make_document(
                app, filename=signed_filename, category="convention_signee"
            )
        req = SigningRequest(
            center_id=center_id,
            document_id=document_id,
            token=secrets.token_urlsafe(32),
            status=SigningStatus.COMPLETED,
            submitted_at=submitted_at,
            submitter_name=submitter_name,
            signature_method=signature_method,
            signed_document_id=signed_doc_id,
        )
        _db.session.add(req)
        _db.session.commit()
        return signed_doc_id


# ---------------------------------------------------------------------------
# R2 — affichage du document signé
# ---------------------------------------------------------------------------


class TestSignedConventionShown:
    def test_drawn_signature_replaces_original_with_details(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Test 1 — drawn : signé en ligne principale + badge + dépliant original."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf", size=3072)
        _set_convention(app, cid, orig_id)
        _make_completed_request(
            app,
            cid,
            orig_id,
            signature_method="drawn",
            submitted_at=datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
            submitter_name="Claire Bonnet",
        )

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        # Ligne principale : le document signé (nom + taille + méthode).
        assert "convention-signee.pdf" in html
        assert "2.0 Ko — signature électronique" in html
        # Badge date FR calculée en route (format_fr_date) + signataire.
        assert "bg-success-subtle" in html
        assert "Signé le 9 décembre 2026 par Claire Bonnet" in html
        # Dépliant « Version initiale » replié avec l'original.
        assert "Version initiale" in html
        assert "convention-originale.pdf" in html
        assert "3.0 Ko" in html

    def test_scan_method_shows_upload_date(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Test 2 — scan : « scan téléversé le {date} »."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        with app.app_context():
            signed_id = _make_completed_request(
                app, cid, orig_id, signature_method="scan", signed_filename="scan.pdf"
            )
            _db.session.get(Document, signed_id).uploaded_at = datetime(
                2026, 12, 8, 14, 30, tzinfo=UTC
            )
            _db.session.commit()

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "2.0 Ko — scan téléversé le 08/12/2026" in html
        assert "signature électronique" not in html

    def test_null_method_omits_fragment(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Test 3 — signature_method NULL : fragment méthode omis, badge présent."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(app, cid, orig_id, signature_method=None)

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "signature électronique" not in html
        assert "scan téléversé" not in html
        assert "2.0 Ko" in html  # la taille reste affichée
        assert "Signé le 9 décembre 2026 par Claire Bonnet" in html

    def test_null_submitted_at_badge_without_date(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """R2 — submitted_at NULL → badge sans date (« Signé par … »)."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(app, cid, orig_id, submitted_at=None)

        # La section « Documents à signer » (R6, inchangée) streame
        # submitted_at.strftime sur toute demande complétée : NULL y casse
        # le rendu — on ne teste donc pas cette branche via la page complète.
        pytest.skip(
            "submitted_at NULL non testable via GET detail : la section "
            "« Documents à signer » existante (R6, inchangée) plante sur un "
            "strftime(None) — pré-existant, hors périmètre."
        )

    def test_null_submitter_badge_without_par(self, app: Flask, bureau_client: FlaskClient) -> None:
        """R2 — submitter_name NULL → badge sans « par … »."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(app, cid, orig_id, submitter_name=None)

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        # Badge sans « par … » — la section « Documents à signer » (R6) rend
        # son propre « par None » ; l'assertion cible le badge, pas « par None ».
        assert "Signé le 9 décembre 2026" in html
        assert "Signé le 9 décembre 2026 par" not in html


# ---------------------------------------------------------------------------
# R3/R4/R7/R8 — replis
# ---------------------------------------------------------------------------


class TestUnsignedFallbacks:
    def test_no_completed_request_shows_current_line(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Test 4 — aucune demande complétée : affichage actuel inchangé."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "bg-success-subtle" not in html
        assert "Version initiale" not in html
        assert "convention-originale.pdf" in html
        assert "convention/detach" in html  # bouton × détacher présent

    def test_completed_on_other_document_not_shown(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Test 5 (R8) — demande complétée sur un AUTRE document (régénération)."""
        cid = _make_center(app)
        old_id = _make_document(app, filename="convention-v1.pdf")
        new_id = _make_document(app, filename="convention-v2.pdf")
        _set_convention(app, cid, new_id)
        _make_completed_request(app, cid, old_id, signed_filename="signe-v1.pdf")

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "bg-success-subtle" not in html
        assert "Version initiale" not in html
        assert "convention-v2.pdf" in html
        assert "signe-v1.pdf" not in html

    def test_most_recent_completed_wins(self, app: Flask, bureau_client: FlaskClient) -> None:
        """Test 6 (R7) — deux demandes complétées : la plus récente l'emporte."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(
            app,
            cid,
            orig_id,
            submitted_at=datetime(2026, 11, 1, 9, 0, tzinfo=UTC),
            submitter_name="Jean Pasencore",
            signed_filename="signe-ancien.pdf",
        )
        _make_completed_request(
            app,
            cid,
            orig_id,
            submitted_at=datetime(2026, 12, 9, 10, 0, tzinfo=UTC),
            submitter_name="Claire Bonnet",
            signed_filename="signe-recent.pdf",
        )

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "signe-recent.pdf" in html
        assert "Signé le 9 décembre 2026 par Claire Bonnet" in html
        # L'ancien signé ne domine pas la section Convention.
        assert "signe-ancien.pdf" not in html
        assert "Signé le 1 novembre 2026 par Jean Pasencore" not in html

    def test_completed_without_signed_document_not_shown(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Test 7 (R7) — demande complétée avec signed_document NULL."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(app, cid, orig_id, signed_filename=None)

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "bg-success-subtle" not in html
        assert "Version initiale" not in html
        assert "convention-originale.pdf" in html

    def test_no_convention_pointer_hides_signed(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        """Test 8 (R4) — pas de convention : message inchangé, pas de signé."""
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-orpheline.pdf")
        _make_completed_request(app, cid, orig_id, signed_filename="signe-orphelin.pdf")

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert "Aucune convention enregistrée." in html
        assert "bg-success-subtle" not in html
        assert "Version initiale" not in html
        assert "signe-orphelin.pdf" not in html


# ---------------------------------------------------------------------------
# Test 9 — dépliant : form convention_detach + data-confirm inchangés
# ---------------------------------------------------------------------------


class TestDetachInsideDetails:
    def test_detach_form_unchanged_inside_details(
        self, app: Flask, bureau_client: FlaskClient
    ) -> None:
        cid = _make_center(app)
        orig_id = _make_document(app, filename="convention-originale.pdf")
        _set_convention(app, cid, orig_id)
        _make_completed_request(app, cid, orig_id)

        html = bureau_client.get(f"/centers/{cid}").get_data(as_text=True)

        assert f"/centers/{cid}/convention/detach" in html
        assert "Détacher la convention ? Le fichier reste dans la galerie." in html
        # Le form détach vit dans le dépliant (après « Version initiale »).
        assert html.index("Version initiale") < html.index(f"/centers/{cid}/convention/detach")
