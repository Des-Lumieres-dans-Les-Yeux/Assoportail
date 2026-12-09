"""Tests — signature électronique des conventions (spec 2026-12-09).

§1 viewer inline · §2 normalisation image + tracé/import · §3 consentement &
audit · §4 PDF signé (re-rendu convention générée vs tampon pypdf) · §5
stockage/notification/repli Drive · §6 téléchargement du PDF signé + page de
succès · §7 repli scan (régression) · limiters inchangés.
"""

import base64
import io
import os
import secrets
from collections.abc import Iterator
from datetime import date
from unittest.mock import patch

import pytest
from flask import Flask
from flask.testing import FlaskClient
from PIL import Image

# Importé pour que le target patch("app.services.mailer.…") se résolve.
import app.services.mailer  # noqa: F401
from app.extensions import db as _db
from app.models.center import Center, CenterContact, SigningRequest, SigningStatus
from app.models.document import Document, DocumentType
from app.models.machine import Machine, MachineInstallation
from app.services.signature import (
    SignatureImageError,
    SignatureStampError,
    compute_stamp_placement,
    format_fr_date,
    normalize_signature_image,
    parse_signature_data_uri,
    stamp_last_page,
)

# ---------------------------------------------------------------------------
# Helpers — données de test
# ---------------------------------------------------------------------------


def _make_center(app: Flask, *, name: str = "Centre de loisirs Les Tournesols") -> int:
    with app.app_context():
        c = Center(name=name, city="Illkirch-Graffenstaden", zip_code="67400")
        _db.session.add(c)
        _db.session.commit()
        return c.id


def _make_machine(app: Flask) -> int:
    with app.app_context():
        m = Machine(model="Twilight Zone", manufacturer="Williams", status="stock")
        _db.session.add(m)
        _db.session.commit()
        return m.id


def _install(app: Flask, machine_id: int, center_id: int) -> None:
    with app.app_context():
        inst = MachineInstallation(
            machine_id=machine_id, center_id=center_id, installed_at=date.today()
        )
        _db.session.add(inst)
        _db.session.commit()


def _add_contact(app: Flask, center_id: int, *, email: str = "contact@centre.fr") -> None:
    with app.app_context():
        c = CenterContact(center_id=center_id, name="Responsable", email=email)
        _db.session.add(c)
        _db.session.commit()


def _store_document(
    app: Flask,
    *,
    data: bytes,
    category: str,
    original_filename: str,
    mime_type: str = "application/pdf",
    doc_type: str = DocumentType.CONTRACT.value,
) -> int:
    """Crée un Document + son fichier sur disque, comme les routes d'upload."""
    with app.app_context():
        stored = f"test_{secrets.token_hex(8)}_{original_filename}"
        subdir = {"contract": "contracts"}.get(doc_type, "documents")
        folder = os.path.join(app.config["UPLOAD_FOLDER"], subdir)
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, stored), "wb") as fh:
            fh.write(data)
        doc = Document(
            original_filename=original_filename,
            stored_filename=stored,
            type=doc_type,
            category=category,
            mime_type=mime_type,
            size_bytes=len(data),
            description="document de test",
        )
        _db.session.add(doc)
        _db.session.commit()
        return doc.id


def _make_signing_request(
    app: Flask, center_id: int, document_id: int | None, *, token: str | None = None
) -> str:
    with app.app_context():
        req = SigningRequest(
            center_id=center_id,
            document_id=document_id,
            token=token or secrets.token_urlsafe(32),
            status=SigningStatus.PENDING,
        )
        _db.session.add(req)
        _db.session.commit()
        return req.token


def _sig_png(*, width: int = 300, height: int = 100, box=None) -> bytes:
    """PNG transparent avec un rectangle sombre dans ``box`` (bords exclus).

    ``d.rectangle`` est inclusif des bords : on dessine jusqu'à ``box[i]-1``
    pour que le recadrage rende exactement la taille de ``box``.
    """
    from PIL import ImageDraw

    img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    if box is None:
        box = (width // 5, height // 5, width - width // 5, height - height // 5)
    d.rectangle((box[0], box[1], box[2] - 1, box[3] - 1), fill=(28, 61, 143, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _data_uri(png: bytes, mime: str = "image/png") -> str:
    return f"data:{mime};base64," + base64.b64encode(png).decode("ascii")


def _text_segments(page):
    """[(texte, y_baseline)] via visitor pypdf — y en coordonnées page."""
    segs = []

    def _v(text, cm, tm, fd, fs):
        if text and text.strip():
            segs.append((text.strip(), cm[1] * tm[4] + cm[3] * tm[5] + cm[5]))

    page.extract_text(visitor_text=_v)
    return segs


@pytest.fixture(scope="module")
def uploaded_convention_pdf() -> bytes:
    """PDF 2 pages avec texte en haut de chaque page — « document uploadé »."""
    from weasyprint import HTML

    return HTML(
        string=(
            "<!doctype html><html><head><meta charset='utf-8'>"
            "<style>@page{size:A4;margin:20mm}body{font-family:sans-serif;font-size:11px}</style>"
            "</head><body><p>Convention uploadée — page 1, texte en haut.</p>"
            "<div style='page-break-before:always'></div>"
            "<p>Page 2 — Pour le Bénéficiaire.</p></body></html>"
        )
    ).write_pdf()


def _sign_payload(**overrides) -> dict:
    payload = {
        "submitter_name": "Claire Bonnet",
        "consent": "on",
        "signature_method": "drawn",
        "signature_data": _data_uri(_sig_png()),
        "notes": "",
    }
    payload.update(overrides)
    return payload


def _purge_limiter_keys(app: Flask, token: str) -> None:
    import redis

    r = redis.from_url(app.config["RATELIMIT_STORAGE_URI"])
    for key in r.scan_iter(match=f"*{token}*"):
        r.delete(key)


# ---------------------------------------------------------------------------
# §2 — normalisation Pillow (unitaire, sans base)
# ---------------------------------------------------------------------------


class TestNormalizeSignatureImage:
    def test_crops_empty_margins(self) -> None:
        png = _sig_png(width=400, height=200, box=(100, 50, 300, 150))
        out = normalize_signature_image(png)
        with Image.open(io.BytesIO(out)) as img:
            assert img.size == (200, 100)

    def test_resizes_to_max_1200_width(self) -> None:
        png = _sig_png(width=2000, height=400, box=(0, 100, 2000, 300))
        out = normalize_signature_image(png)
        with Image.open(io.BytesIO(out)) as img:
            assert img.width == 1200
            assert img.height == 120  # proportionnel

    def test_converts_to_rgba_png_without_exif(self) -> None:
        exif = Image.Exif()
        exif[271] = "MonAppareil"  # tag Make
        buf = io.BytesIO()
        jpg = Image.new("RGB", (60, 30), (255, 255, 255))
        from PIL import ImageDraw

        ImageDraw.Draw(jpg).rectangle((5, 5, 55, 25), fill=(0, 0, 0))
        jpg.save(buf, format="JPEG", exif=exif)
        out = normalize_signature_image(buf.getvalue())
        with Image.open(io.BytesIO(out)) as img:
            assert img.format == "PNG"
            assert img.mode == "RGBA"
            assert "exif" not in img.info
            assert not img.getexif()

    def test_rejects_non_image(self) -> None:
        with pytest.raises(SignatureImageError, match="illisible"):
            normalize_signature_image(b"ceci n'est pas une image")

    def test_rejects_animated_gif(self) -> None:
        frames = [Image.new("RGB", (40, 40), c) for c in ((255, 0, 0), (0, 255, 0))]
        buf = io.BytesIO()
        frames[0].save(buf, format="GIF", save_all=True, append_images=frames[1:])
        with pytest.raises(SignatureImageError):
            normalize_signature_image(buf.getvalue())

    def test_rejects_animated_png(self) -> None:
        frames = [Image.new("RGBA", (40, 40), (i * 60, 0, 0, 255)) for i in (1, 2)]
        buf = io.BytesIO()
        frames[0].save(buf, format="PNG", save_all=True, append_images=frames[1:])
        with pytest.raises(SignatureImageError, match="animée"):
            normalize_signature_image(buf.getvalue())

    def test_rejects_oversize(self) -> None:
        blob = b"x" * (5 * 1024 * 1024 + 1)
        with pytest.raises(SignatureImageError, match="5 Mo"):
            normalize_signature_image(blob)

    def test_rejects_empty_signature(self) -> None:
        png = _sig_png()  # transparent aux bords mais trait au centre → valide
        assert normalize_signature_image(png)
        blank = Image.new("RGBA", (80, 40), (0, 0, 0, 0))
        buf = io.BytesIO()
        blank.save(buf, format="PNG")
        with pytest.raises(SignatureImageError, match="vide"):
            normalize_signature_image(buf.getvalue())

    def test_rejects_truncated_image(self) -> None:
        png = _sig_png()
        with pytest.raises(SignatureImageError, match="illisible"):
            normalize_signature_image(png[: len(png) // 2])


class TestParseSignatureDataUri:
    def test_roundtrip_png(self) -> None:
        png = _sig_png()
        assert parse_signature_data_uri(_data_uri(png)) == png

    def test_roundtrip_jpeg(self) -> None:
        buf = io.BytesIO()
        Image.new("RGB", (10, 10), (255, 255, 255)).save(buf, format="JPEG")
        uri = _data_uri(buf.getvalue(), mime="image/jpeg")
        assert parse_signature_data_uri(uri) == buf.getvalue()

    def test_rejects_empty(self) -> None:
        with pytest.raises(SignatureImageError, match="manquante"):
            parse_signature_data_uri("")

    def test_rejects_wrong_mime(self) -> None:
        with pytest.raises(SignatureImageError):
            parse_signature_data_uri(_data_uri(_sig_png(), mime="image/gif"))

    def test_rejects_corrupt_base64(self) -> None:
        with pytest.raises(SignatureImageError, match="illisible"):
            parse_signature_data_uri("data:image/png;base64,!!!!pas-du-base64!!!!")


class TestFormatFrDate:
    def test_december(self) -> None:
        assert format_fr_date(date(2026, 12, 9)) == "9 décembre 2026"

    def test_january_first(self) -> None:
        assert format_fr_date(date(2026, 1, 1)) == "1er janvier 2026"


# ---------------------------------------------------------------------------
# §4 — tampon pypdf sur autre document (unitaire)
# ---------------------------------------------------------------------------


class TestStampLastPage:
    def test_keeps_page_count_adds_image_and_text(self, uploaded_convention_pdf: bytes) -> None:
        from pypdf import PdfReader

        out = stamp_last_page(
            uploaded_convention_pdf,
            _sig_png(),
            ["Claire Bonnet — signature électronique", "Demande de signature n° 42"],
        )
        reader = PdfReader(io.BytesIO(out))
        assert len(reader.pages) == 2
        last = reader.pages[-1]
        xobjects = last["/Resources"].get("/XObject")
        assert xobjects is not None
        subtypes = [str(v["/Subtype"]) for v in xobjects.values()]
        assert "/Image" in subtypes
        text = last.extract_text()
        assert "Claire Bonnet" in text
        assert "signature électronique" in text or "électronique" in text
        assert "Demande de signature n° 42" in text

    def test_attribution_placed_below_existing_text(self, uploaded_convention_pdf: bytes) -> None:
        from pypdf import PdfReader

        out = stamp_last_page(
            uploaded_convention_pdf,
            _sig_png(),
            ["Claire Bonnet — signature électronique", "Demande de signature n° 7"],
        )
        stamped = PdfReader(io.BytesIO(out)).pages[-1]
        segs = _text_segments(stamped)
        attribution_ys = [
            y for t, y in segs if "électronique" in t or "signature" in t.lower() or "Demande" in t
        ]
        original_ys = [y for t, y in segs if "Pour le Bénéficiaire" in t]
        assert attribution_ys and original_ys
        # Le tampon est entièrement sous le texte d'origine (pas de chevauchement).
        assert max(attribution_ys) < min(original_ys)


class TestComputeStampPlacement:
    def test_roomy_page_places_at_bottom_centered(self) -> None:
        scale, tx, ty = compute_stamp_placement(
            page_w=595.0, page_h=842.0, min_text_y=700.0, stamp_w=240.0, stamp_h=90.0
        )
        assert scale == 1.0
        assert ty == 14.0
        assert tx == pytest.approx((595.0 - 240.0) / 2)

    def test_tight_band_scales_down(self) -> None:
        scale, _tx, _ty = compute_stamp_placement(
            page_w=595.0, page_h=842.0, min_text_y=80.0, stamp_w=240.0, stamp_h=90.0
        )
        assert scale == pytest.approx((80.0 - 6.0 - 14.0) / 90.0)

    def test_full_page_raises(self) -> None:
        with pytest.raises(SignatureStampError):
            compute_stamp_placement(
                page_w=595.0, page_h=842.0, min_text_y=40.0, stamp_w=240.0, stamp_h=90.0
            )


# ---------------------------------------------------------------------------
# §1 — visualisation inline (routes)
# ---------------------------------------------------------------------------


class TestInlineViewer:
    def test_inline_route_serves_pdf_inline(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 inline-test", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        response = client.get(f"/centers/sign/{token}/document/inline")
        assert response.status_code == 200
        assert "inline" in response.headers["Content-Disposition"]
        assert response.headers["Cache-Control"] == "private, no-store"
        assert response.mimetype == "application/pdf"

    def test_inline_unknown_token_404(self, client: FlaskClient) -> None:
        assert client.get("/centers/sign/token-inconnu/document/inline").status_code == 404

    def test_inline_cancelled_404(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 x", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            req.status = SigningStatus.CANCELLED
            _db.session.commit()
        assert client.get(f"/centers/sign/{token}/document/inline").status_code == 404

    def test_inline_missing_document_404(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        token = _make_signing_request(app, cid, None)
        assert client.get(f"/centers/sign/{token}/document/inline").status_code == 404

    def test_existing_download_route_still_attachment(
        self, app: Flask, client: FlaskClient
    ) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 dl", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        response = client.get(f"/centers/sign/{token}/document")
        assert response.status_code == 200
        assert "attachment" in response.headers["Content-Disposition"]


# ---------------------------------------------------------------------------
# §5/§1 — limiters inchangés (30/h sur les routes document, activées à chaud)
# ---------------------------------------------------------------------------


@pytest.fixture
def limited_app(app: Flask) -> Iterator[Flask]:
    """App dédiée avec le rate limiting activé (l'app de session l'a désactivé).

    ``limiter.init_app`` court-circuite si ``RATELIMIT_ENABLED`` est faux à
    l'init : on re-crée une app et on ré-initialise le singleton limiter
    dessus, puis on le désactive à la fin pour ne pas contaminer la session.
    """
    from app import create_app
    from app.extensions import limiter

    test_app = create_app("test")
    test_app.config["RATELIMIT_ENABLED"] = True
    limiter.init_app(test_app)
    limiter.enabled = True
    try:
        yield test_app
    finally:
        limiter.enabled = False


class TestTokenRouteLimits:
    def test_inline_route_limited_to_30_per_hour(self, app: Flask, limited_app: Flask) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 lim", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id, token=f"lim-inline-{secrets.token_hex(8)}")
        client = limited_app.test_client()
        try:
            statuses = [
                client.get(f"/centers/sign/{token}/document/inline").status_code for _ in range(31)
            ]
        finally:
            _purge_limiter_keys(app, token)
        assert statuses[:30] == [200] * 30
        assert statuses[30] == 429

    def test_existing_download_route_still_limited_30(self, app: Flask, limited_app: Flask) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 lim2", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id, token=f"lim-dl-{secrets.token_hex(8)}")
        client = limited_app.test_client()
        try:
            statuses = [
                client.get(f"/centers/sign/{token}/document").status_code for _ in range(31)
            ]
        finally:
            _purge_limiter_keys(app, token)
        assert statuses[:30] == [200] * 30
        assert statuses[30] == 429


# ---------------------------------------------------------------------------
# §2/§3/§4/§5 — signature électronique bout-en-bout (tracé)
# ---------------------------------------------------------------------------


class TestElectronicSigningDrawn:
    def test_generated_convention_is_re_rendered_with_signature(
        self,
        app: Flask,
        client: FlaskClient,
        bureau_client: FlaskClient,
        bureau_user,
    ) -> None:
        cid = _make_center(app)
        mid = _make_machine(app)
        _install(app, mid, cid)
        _add_contact(app, cid)

        # Le bureau génère la convention → marqueur « générée par l'appli ».
        response = bureau_client.post(f"/centers/{cid}/convention/generate")
        assert response.status_code in (301, 302)
        with app.app_context():
            center = _db.session.get(Center, cid)
            assert center is not None
            gen_doc = center.convention_document
            assert gen_doc is not None
            assert gen_doc.category == "convention_generee"
            document_id = gen_doc.id
            center_name = center.name

        token = _make_signing_request(app, cid, document_id)

        with patch("app.services.mailer.send_signing_completed_email") as mock_notify:
            post = client.post(f"/centers/sign/{token}", data=_sign_payload())

        assert post.status_code in (301, 302)
        assert f"/centers/sign/{token}" in post.headers["Location"]

        from pypdf import PdfReader

        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.COMPLETED
            # §3 — piste d'audit
            assert req.signature_method == "drawn"
            assert req.sign_ip == "127.0.0.1"
            assert req.consent_version == "2026-12-09"
            assert req.submitter_name == "Claire Bonnet"
            assert req.submitted_at is not None
            # §5 — Document signature lié (category signature_image) + PDF signé
            assert req.signature_document is not None
            assert req.signature_document.category == "signature_image"
            assert req.signature_document.mime_type == "image/png"
            sig_path = os.path.join(
                app.config["UPLOAD_FOLDER"], "documents", req.signature_document.stored_filename
            )
            assert os.path.isfile(sig_path)
            assert req.signed_document is not None
            assert req.signed_document.category == "convention_signee"
            signed_path = os.path.join(
                app.config["UPLOAD_FOLDER"], "contracts", req.signed_document.stored_filename
            )
            assert os.path.isfile(signed_path)
            with open(signed_path, "rb") as fh:
                signed_pdf = fh.read()
            # Notification bureau appelée (mock)
            mock_notify.assert_called_once()

        reader = PdfReader(io.BytesIO(signed_pdf))
        assert len(reader.pages) >= 2  # corps + annexe
        # §4 — image de signature sur la page « Pour le Bénéficiaire »
        beneficiary_pages = [
            i
            for i, p in enumerate(reader.pages)
            if "Pour le Bénéficiaire" in (p.extract_text() or "")
        ]
        assert beneficiary_pages, "page Beneficiaire introuvable dans le PDF rendu"
        page = reader.pages[beneficiary_pages[0]]
        xobjects = page["/Resources"].get("/XObject")
        assert xobjects is not None
        assert "/Image" in [str(v["/Subtype"]) for v in xobjects.values()]
        # Ligne d'attribution extractible (nom + mention signature électronique)
        all_text = "\n".join(p.extract_text() or "" for p in reader.pages)
        assert "Claire Bonnet" in all_text
        assert "signature électronique" in all_text or "électronique" in all_text
        assert center_name in all_text

    def test_imported_signature_records_method(
        self, app: Flask, client: FlaskClient, uploaded_convention_pdf: bytes
    ) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=uploaded_convention_pdf, category="convention", original_filename="conv.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        buf = io.BytesIO()
        Image.open(io.BytesIO(_sig_png())).convert("RGB").save(buf, format="JPEG")
        payload = _sign_payload(
            signature_method="imported",
            signature_data=_data_uri(buf.getvalue(), mime="image/jpeg"),
        )
        with patch("app.services.mailer.send_signing_completed_email"):
            post = client.post(f"/centers/sign/{token}", data=payload)
        assert post.status_code in (301, 302)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.COMPLETED
            assert req.signature_method == "imported"

    def test_uploaded_document_gets_stamp_last_page(
        self, app: Flask, client: FlaskClient, uploaded_convention_pdf: bytes
    ) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=uploaded_convention_pdf, category="convention", original_filename="conv.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        with patch("app.services.mailer.send_signing_completed_email"):
            post = client.post(f"/centers/sign/{token}", data=_sign_payload())
        assert post.status_code in (301, 302)

        from pypdf import PdfReader

        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.COMPLETED
            assert req.signed_document is not None
            signed_path = os.path.join(
                app.config["UPLOAD_FOLDER"], "contracts", req.signed_document.stored_filename
            )
            with open(signed_path, "rb") as fh:
                signed_pdf = fh.read()

        reader = PdfReader(io.BytesIO(signed_pdf))
        assert len(reader.pages) == 2  # nombre de pages inchangé
        last = reader.pages[-1]
        xobjects = last["/Resources"].get("/XObject")
        assert xobjects is not None
        assert "/Image" in [str(v["/Subtype"]) for v in xobjects.values()]
        text = last.extract_text()
        assert "Claire Bonnet" in text
        assert "électronique" in text
        assert f"Demande de signature n° {req.id}" in text or "Demande de signature" in text

    def test_drive_failure_falls_back_to_disk(
        self, app: Flask, client: FlaskClient, uploaded_convention_pdf: bytes
    ) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=uploaded_convention_pdf, category="convention", original_filename="conv.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        with (
            patch.dict(app.config, {"GOOGLE_SHARED_DRIVE_ID": "dossier-drive-test"}),
            patch(
                "app.services.drive.DriveService.from_db",
                side_effect=RuntimeError("drive indisponible"),
            ),
            patch("app.services.mailer.send_signing_completed_email"),
        ):
            post = client.post(f"/centers/sign/{token}", data=_sign_payload())
        assert post.status_code in (301, 302)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.COMPLETED
            assert req.signed_document is not None
            path = os.path.join(
                app.config["UPLOAD_FOLDER"], "contracts", req.signed_document.stored_filename
            )
            assert os.path.isfile(path)


# ---------------------------------------------------------------------------
# §3 — validations et formulaire conservé
# ---------------------------------------------------------------------------


class TestElectronicSigningValidation:
    def test_missing_name_errors_and_keeps_form(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 v", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        payload = _sign_payload(submitter_name="")
        response = client.post(f"/centers/sign/{token}", data=payload)
        assert response.status_code == 200
        assert "Veuillez indiquer votre nom" in response.get_data(as_text=True)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.PENDING

    def test_missing_consent_errors_and_keeps_name(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 v", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        payload = _sign_payload()
        payload.pop("consent")
        response = client.post(f"/centers/sign/{token}", data=payload)
        html = response.get_data(as_text=True)
        assert response.status_code == 200
        assert "accepter" in html
        # Formulaire conservé : le nom saisie est représenté.
        assert 'value="Claire Bonnet"' in html
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.PENDING

    def test_missing_signature_errors(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 v", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        payload = _sign_payload()
        payload["signature_data"] = ""
        response = client.post(f"/centers/sign/{token}", data=payload)
        assert response.status_code == 200
        assert "Signature manquante" in response.get_data(as_text=True)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.PENDING

    def test_corrupt_base64_errors(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 v", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        payload = _sign_payload(signature_data="data:image/png;base64,!!!!corrompu!!!!")
        response = client.post(f"/centers/sign/{token}", data=payload)
        assert response.status_code == 200
        assert "illisible" in response.get_data(as_text=True)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.PENDING

    def test_invalid_signature_method_errors(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 v", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        payload = _sign_payload(signature_method="clavier")
        response = client.post(f"/centers/sign/{token}", data=payload)
        assert response.status_code == 200
        assert "Méthode de signature invalide" in response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# §6 — téléchargement du PDF signé + page de succès / revisit
# ---------------------------------------------------------------------------


class TestSignedDocumentRetrieval:
    def _completed_via_scan(self, app: Flask, client: FlaskClient) -> str:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 a-signer", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        with patch("app.services.mailer.send_signing_completed_email"):
            client.post(
                f"/centers/sign/{token}",
                data={
                    "submitter_name": "Marie",
                    "notes": "",
                    "signed_file": (io.BytesIO(b"%PDF-1.4 scan-final"), "scan.pdf"),
                },
                content_type="multipart/form-data",
            )
        return token

    def test_signed_download_ok(self, app: Flask, client: FlaskClient) -> None:
        token = self._completed_via_scan(app, client)
        response = client.get(f"/centers/sign/{token}/signed.pdf")
        assert response.status_code == 200
        assert "attachment" in response.headers["Content-Disposition"]
        assert response.data == b"%PDF-1.4 scan-final"

    def test_signed_download_unknown_token_404(self, client: FlaskClient) -> None:
        assert client.get("/centers/sign/inconnu/signed.pdf").status_code == 404

    def test_signed_download_cancelled_404(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        token = _make_signing_request(app, cid, None)
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            req.status = SigningStatus.CANCELLED
            _db.session.commit()
        assert client.get(f"/centers/sign/{token}/signed.pdf").status_code == 404

    def test_signed_download_not_yet_signed_404(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        token = _make_signing_request(app, cid, None)
        assert client.get(f"/centers/sign/{token}/signed.pdf").status_code == 404

    def test_success_and_revisit_show_download_button(
        self, app: Flask, client: FlaskClient
    ) -> None:
        token = self._completed_via_scan(app, client)
        response = client.get(f"/centers/sign/{token}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Document signé" in html
        assert "Télécharger le PDF signé" in html
        assert "notifiée" in html
        # Le formulaire de signature a disparu (état « déjà signé »).
        assert 'id="sig-canvas"' not in html
        assert 'name="signature_data"' not in html
        assert f"/centers/sign/{token}/signed.pdf" in html


# ---------------------------------------------------------------------------
# §7 — repli scan (régression)
# ---------------------------------------------------------------------------


class TestScanFallback:
    def test_scan_flow_unchanged(self, app: Flask, client: FlaskClient, bureau_user) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 a-signer", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        with patch("app.services.mailer.send_signing_completed_email") as mock_notify:
            post = client.post(
                f"/centers/sign/{token}",
                data={
                    "submitter_name": "Marie Curie",
                    "notes": "scan papier",
                    "signed_file": (io.BytesIO(b"%PDF-1.4 scan-ok"), "scan.pdf"),
                },
                content_type="multipart/form-data",
            )
        assert post.status_code in (301, 302)
        mock_notify.assert_called_once()
        with app.app_context():
            req = _db.session.scalars(
                _db.select(SigningRequest).where(SigningRequest.token == token)
            ).one()
            assert req.status == SigningStatus.COMPLETED
            assert req.signature_method == "scan"
            assert req.submitter_name == "Marie Curie"
            assert req.notes == "scan papier"
            assert req.consent_version is None
            assert req.signature_document_id is None
            assert req.signed_document is not None
            path = os.path.join(
                app.config["UPLOAD_FOLDER"], "contracts", req.signed_document.stored_filename
            )
            with open(path, "rb") as fh:
                assert fh.read() == b"%PDF-1.4 scan-ok"

    def test_scan_page_offers_alternative_method(self, app: Flask, client: FlaskClient) -> None:
        cid = _make_center(app)
        doc_id = _store_document(
            app, data=b"%PDF-1.4 x", category="convention", original_filename="c.pdf"
        )
        token = _make_signing_request(app, cid, doc_id)
        response = client.get(f"/centers/sign/{token}")
        assert response.status_code == 200
        html = response.get_data(as_text=True)
        assert "Autre méthode — envoyer un scan" in html
        # §1 — viewer inline présent pour un PDF
        assert f"/centers/sign/{token}/document/inline" in html
        # Libellés existants repris verbatim
        assert "Document à signer" in html
        assert "Votre nom" in html
        assert "Remarques" in html
        assert "Télécharger" in html
        # §3 — case de consentement + texte de traçabilité
        assert "J'ai lu la convention et je l'accepte" in html
        assert "adresse IP" in html
