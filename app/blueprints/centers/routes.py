"""Centers blueprint routes — management, breakdown reporting, guestbook."""

import base64
import hashlib
import hmac as _hmac
import logging
import mimetypes
import os
import re
import secrets
from datetime import UTC, date, datetime

from flask import (
    Response,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from app.blueprints.centers import bp
from app.blueprints.centers.forms import (
    BreakdownReportForm,
    CenterContactForm,
    CenterForm,
    FeedbackForm,
    InstallationRequestForm,
)
from app.blueprints.documents.routes import _detect_mime
from app.decorators import bureau_required, permission_required
from app.extensions import db, limiter, token_route_limiter_key
from app.models.center import (
    Center,
    CenterContact,
    CenterFeedback,
    CenterStatus,
    SignatureMethod,
    SigningRequest,
    SigningStatus,
)
from app.models.document import Document, DocumentType, center_documents
from app.models.machine import Machine, MachineInstallation, MachineStatus, MaintenanceRecord
from app.models.task import Task, TaskSource, TaskStatus
from app.models.user import User, UserPermission
from app.services.csv_io import export_centers_csv, parse_centers_csv
from app.services.geocoding import geocode_address

_CONVENTION_EXTS = {
    ".pdf": "application/pdf",
    ".docx": "application/zip",
    ".odt": "application/zip",
}
_CONVENTION_MAX_BYTES = 20 * 1024 * 1024  # 20 MB

# Version du texte de consentement électronique (spec 2026-12-09 §3) —
# conservée sur la demande au moment de la signature (piste d'audit).
_CONSENT_VERSION = "2026-12-09"

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# List and detail
# ---------------------------------------------------------------------------


@bp.route("/")
@permission_required(UserPermission.CENTERS)
def list_centers():
    """List centers with optional name/city search and status filter."""
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    page = request.args.get("page", 1, type=int)

    stmt = (
        db.select(Center)
        .options(
            selectinload(Center.installations).selectinload(MachineInstallation.machine),
            selectinload(Center.contacts),
        )
        .order_by(Center.name)
    )
    if q:
        pattern = f"%{q}%"
        stmt = stmt.where(db.or_(Center.name.ilike(pattern), Center.city.ilike(pattern)))
    if status and status in {s.value for s in CenterStatus}:
        stmt = stmt.where(Center.status == status)

    pagination = db.paginate(stmt, page=page, per_page=25, error_out=False)

    # Auto-sync: centres with active installations should be "active"
    dirty = False
    for center in pagination.items:
        if center.active_installations and center.status == CenterStatus.PROSPECT:
            center.status = CenterStatus.ACTIVE
            dirty = True
    if dirty:
        db.session.commit()

    pending_requests_count = 0
    if current_user.has_permission(UserPermission.CENTERS):
        from app.models.center import InstallationRequest

        pending_requests_count = (
            db.session.scalar(
                db.select(db.func.count(InstallationRequest.id)).where(
                    InstallationRequest.status == "pending"
                )
            )
            or 0
        )

    return render_template(
        "centers/list.html",
        centers=pagination.items,
        pagination=pagination,
        q=q,
        status=status,
        CenterStatus=CenterStatus,
        pending_requests_count=pending_requests_count,
    )


# ---------------------------------------------------------------------------
# CSV export — bureau only
# ---------------------------------------------------------------------------


@bp.route("/export.csv")
@bureau_required
def export_csv():
    """Export all centers (with contacts) as a CSV file."""
    centers = db.session.scalars(
        db.select(Center).options(selectinload(Center.contacts)).order_by(Center.name)
    ).all()
    csv_data = export_centers_csv(centers)
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=centres.csv"},
    )


# ---------------------------------------------------------------------------
# CSV import — bureau only
# ---------------------------------------------------------------------------


@bp.route("/import", methods=["POST"])
@bureau_required
def import_csv():
    """Import centers (with contacts) from an uploaded CSV file."""
    file = request.files.get("csv_file")
    if not file or not file.filename:
        flash("Aucun fichier sélectionné.", "warning")
        return redirect(url_for("centers.list_centers"))

    rows, errors = parse_centers_csv(file.read())

    if errors:
        for e in errors:
            flash(e, "danger")
        if not rows:
            return redirect(url_for("centers.list_centers"))

    created = 0
    for row in rows:
        # Skip if a center with the exact same name already exists
        existing = db.session.scalars(db.select(Center).where(Center.name == row["name"])).first()
        if existing:
            flash(f"Centre « {row['name']} » ignoré (existe déjà).", "warning")
            continue

        try:
            status = CenterStatus(row["status"])
        except ValueError:
            status = CenterStatus.PROSPECT

        center = Center(
            name=row["name"],
            address=row["address"],
            city=row["city"],
            zip_code=row["zip_code"],
            status=status,
            notes=row["notes"],
        )
        db.session.add(center)
        db.session.flush()

        for c in row["contacts"]:
            contact = CenterContact(
                center_id=center.id,
                name=c["name"],
                role=c["role"],
                email=c["email"],
                phone=c["phone"],
            )
            db.session.add(contact)

        created += 1

    db.session.commit()
    if created:
        flash(f"{created} centre(s) importé(s).", "success")
    return redirect(url_for("centers.list_centers"))


@bp.route("/<int:center_id>")
@permission_required(UserPermission.CENTERS)
def detail(center_id: int):
    """Render the detail page for a center."""
    center = db.session.get(
        Center,
        center_id,
        options=[
            selectinload(Center.contacts),
            selectinload(Center.installations).selectinload(MachineInstallation.machine),
            selectinload(Center.maintenance_records).selectinload(MaintenanceRecord.machine),
            selectinload(Center.feedbacks),
            selectinload(Center.documents),
            selectinload(Center.convention_document),
            selectinload(Center.signing_requests).selectinload(SigningRequest.document),
            selectinload(Center.signing_requests).selectinload(SigningRequest.signed_document),
        ],
    )
    if center is None:
        abort(404)

    breakdown_form = BreakdownReportForm()
    contact_form = CenterContactForm()

    # Pre-fill the machine-actions modal with this center's current machine.
    active_installations = center.active_installations
    preselect_machine_id = active_installations[0].machine_id if active_installations else None

    # Machines not currently installed anywhere (status=STOCK)
    available_machines = db.session.scalars(
        db.select(Machine)
        .where(Machine.status == MachineStatus.STOCK)
        .order_by(Machine.manufacturer, Machine.model)
    ).all()

    # Options for the unified machine-actions modal (move + breakdown).
    centers_choices = [
        (c.id, f"{c.name} ({c.city})")
        for c in db.session.scalars(
            db.select(Center).where(Center.status != CenterStatus.LOST).order_by(Center.name)
        ).all()
    ]
    members_choices = [
        (u.id, u.full_name)
        for u in db.session.scalars(
            db.select(User)
            .where(User.is_active.is_(True))
            .order_by(User.last_name, User.first_name)
        ).all()
    ]
    all_machines = db.session.scalars(
        db.select(Machine)
        .options(selectinload(Machine.installations).selectinload(MachineInstallation.center))
        .where(Machine.status != MachineStatus.RETIRED)
        .order_by(Machine.manufacturer, Machine.model)
    ).all()

    # Convention signée mise en avant (spec 2026-12-09 convention-signee-
    # affichage R1) : demande complétée la plus récente (submitted_at desc,
    # NULL en dernier) portant sur le pointeur de convention courant et ayant
    # un signed_document. Sans convention pointée → jamais de signed_convention.
    signed_convention = None
    signed_date_fr = None
    if center.convention_document is not None:
        candidates = [
            sr
            for sr in center.signing_requests
            if sr.status == SigningStatus.COMPLETED
            and sr.signed_document is not None
            and sr.document_id == center.convention_document_id
        ]
        if candidates:
            signed_convention = max(
                candidates, key=lambda sr: sr.submitted_at or datetime.min.replace(tzinfo=UTC)
            )
            if signed_convention.submitted_at is not None:
                from app.services.signature import format_fr_date

                signed_date_fr = format_fr_date(signed_convention.submitted_at.date())

    return render_template(
        "centers/detail.html",
        center=center,
        breakdown_form=breakdown_form,
        contact_form=contact_form,
        available_machines=available_machines,
        centers_choices=centers_choices,
        members_choices=members_choices,
        modal_machines=all_machines,
        preselect_machine_id=preselect_machine_id,
        today=date.today().isoformat(),
        signed_convention=signed_convention,
        signed_date_fr=signed_date_fr,
    )


# ---------------------------------------------------------------------------
# Convention document — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/convention", methods=["POST"])
@bureau_required
def convention_upload(center_id: int):
    """Upload or replace the convention document for a center."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    file = request.files.get("convention_file")
    if not file or not file.filename:
        flash("Aucun fichier sélectionné.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))

    raw_name = file.filename
    safe_name = secure_filename(raw_name)
    if not safe_name:
        flash("Nom de fichier invalide.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in _CONVENTION_EXTS:
        flash("Seuls les fichiers PDF, DOCX et ODT sont acceptés pour la convention.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    data = file.read()
    if data[:4] == b"%PDF":
        detected_mime = "application/pdf"
    elif data[:2] == b"PK":
        detected_mime = "application/zip"
    else:
        flash("Contenu du fichier invalide (vérification MIME).", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    if detected_mime != _CONVENTION_EXTS[ext]:
        flash("Le contenu du fichier ne correspond pas à son extension.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    if len(data) > _CONVENTION_MAX_BYTES:
        flash("Le fichier dépasse la limite de 20 Mo.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    name_part = os.path.splitext(safe_name)[0]
    slug = re.sub(r"[^a-z0-9]+", "-", name_part.lower()).strip("-")[:50] or "convention"
    stored_name = f"{date.today().isoformat()}_contract_{slug}-{secrets.token_hex(4)}{ext}"

    doc = Document(
        original_filename=raw_name,
        stored_filename=stored_name,
        type=DocumentType.CONTRACT.value,
        category="convention",
        mime_type=detected_mime,
        size_bytes=len(data),
        uploaded_by_id=current_user.id,
        description=f"Convention — {center.name}",
    )
    db.session.add(doc)
    db.session.flush()

    drive_uploaded = False
    if current_app.config.get("GOOGLE_SHARED_DRIVE_ID"):
        try:
            from app.services.drive import DriveService

            file_id, web_link = DriveService.from_db().upload_file(
                data, raw_name, detected_mime, DocumentType.CONTRACT.value
            )
            doc.drive_file_id = file_id
            doc.drive_web_link = web_link
            drive_uploaded = True
        except Exception as exc:
            logger.warning("Drive upload failed for convention: %s", exc)

    if not drive_uploaded:
        subdir = os.path.join(current_app.config["UPLOAD_FOLDER"], "contracts")
        os.makedirs(subdir, exist_ok=True)
        with open(os.path.join(subdir, stored_name), "wb") as fh:
            fh.write(data)

    center.convention_document_id = doc.id
    db.session.commit()
    flash("Convention téléversée.", "success")
    return redirect(url_for("centers.detail", center_id=center_id))


def _safe_filename(name: str, max_len: int = 40) -> str:
    """Sanitize a name for use in an HTTP Content-Disposition header."""
    return (
        name.encode("ascii", "ignore")
        .decode("ascii")
        .replace(" ", "_")
        .replace("/", "-")
        .replace("_", "-")[:max_len]
    )


def _center_with_convention_data(center_id: int) -> Center | None:
    """Load a center with contacts + active installations eager-loaded for the convention PDF."""
    return db.session.get(
        Center,
        center_id,
        options=[
            selectinload(Center.contacts),
            selectinload(Center.installations).selectinload(MachineInstallation.machine),
        ],
    )


def _render_convention_html(center: Center, signature: dict | None = None) -> str:
    """Render the official loan-agreement HTML for a center (pre-WeasyPrint).

    ``signature`` (spec 2026-12-09 §4) : ``{"data_uri", "name", "date_fr"}``
    pour placer l'image de signature dans l'encadré « Pour le Bénéficiaire »
    du PDF signé ; ``None`` pour la convention non signée.
    """
    from app.models.config import AssociationConfig

    cfg = AssociationConfig.get()
    machines = [inst.machine for inst in center.active_installations]
    return render_template(
        "centers/convention.html",
        center=center,
        cfg=cfg,
        machines=machines,
        today=date.today(),
        signature=signature,
    )


def _render_convention_pdf(center: Center, signature: dict | None = None) -> bytes:
    """Render the official loan-agreement PDF for a center.

    Raises if WeasyPrint is unavailable or rendering fails — callers decide
    whether to flash an error (download) or abort (email attachment), since a
    silent HTML fallback would end up as a wrongly-named attachment.
    """
    from weasyprint import HTML as WP

    return WP(string=_render_convention_html(center, signature=signature)).write_pdf()


@bp.route("/<int:center_id>/convention.pdf")
@permission_required(UserPermission.CENTERS)
def convention_pdf(center_id: int):
    """Generate and serve the center's loan agreement as PDF (not persisted)."""
    center = _center_with_convention_data(center_id)
    if center is None:
        abort(404)
    if not center.active_installations:
        flash("Aucune machine installée — impossible de générer la convention.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))
    try:
        pdf = _render_convention_pdf(center)
    except Exception:
        logger.exception("Failed to render convention PDF for center %d", center_id)
        flash("Échec de la génération du PDF de convention.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))
    safe = _safe_filename(center.name)
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="convention_{safe}.pdf"'},
    )


@bp.route("/<int:center_id>/convention/generate", methods=["POST"])
@bureau_required
def generate_convention(center_id: int):
    """Generate the official convention PDF and attach it to the center as a Document."""
    center = _center_with_convention_data(center_id)
    if center is None:
        abort(404)
    if not center.active_installations:
        flash("Aucune machine installée — impossible de générer la convention.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))
    try:
        pdf = _render_convention_pdf(center)
    except Exception:
        logger.exception("Failed to render convention PDF for center %d", center_id)
        flash("Échec de la génération du PDF de convention.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    slug = re.sub(r"[^a-z0-9]+", "-", center.name.lower()).strip("-")[:50] or "centre"
    # Suffix with a random token: stored_filename is unique, and "Régénérer" is
    # meant to be clicked again the same day (e.g. to fix a typo just noticed).
    suffix = secrets.token_hex(4)
    stored_name = f"{date.today().isoformat()}_contract_convention-{slug}-{suffix}.pdf"

    doc = Document(
        original_filename=f"convention_{slug}.pdf",
        stored_filename=stored_name,
        type=DocumentType.CONTRACT.value,
        # Marqueur « générée par l'appli » (spec 2026-12-09 §4) : seule cette
        # catégorie est re-rendue avec la signature au moment de signer.
        category="convention_generee",
        mime_type="application/pdf",
        size_bytes=len(pdf),
        uploaded_by_id=current_user.id,
        description=f"Convention (générée) — {center.name}",
    )
    db.session.add(doc)
    db.session.flush()

    drive_uploaded = False
    if current_app.config.get("GOOGLE_SHARED_DRIVE_ID"):
        try:
            from app.services.drive import DriveService

            file_id, web_link = DriveService.from_db().upload_file(
                pdf, doc.original_filename, "application/pdf", DocumentType.CONTRACT.value
            )
            doc.drive_file_id = file_id
            doc.drive_web_link = web_link
            drive_uploaded = True
        except Exception as exc:
            logger.warning("Drive upload failed for generated convention: %s", exc)

    if not drive_uploaded:
        subdir = os.path.join(current_app.config["UPLOAD_FOLDER"], "contracts")
        os.makedirs(subdir, exist_ok=True)
        with open(os.path.join(subdir, stored_name), "wb") as fh:
            fh.write(pdf)

    if (
        center.convention_document_id
        and center.convention_document_id != doc.id
        and any(sr.status == SigningStatus.PENDING for sr in center.signing_requests)
    ):
        flash(
            "Une demande de signature en cours pointe vers l'ancienne convention — "
            "pensez à la renvoyer si besoin.",
            "warning",
        )

    center.convention_document_id = doc.id
    db.session.commit()
    flash("Convention générée et attachée au centre.", "success")
    return redirect(url_for("centers.detail", center_id=center_id))


@bp.route("/<int:center_id>/convention/detach", methods=["POST"])
@bureau_required
def convention_detach(center_id: int):
    """Detach the convention document from a center (keeps the file)."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)
    center.convention_document_id = None
    db.session.commit()
    flash("Convention détachée.", "info")
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Center photos — any authenticated user
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/photos", methods=["POST"])
@permission_required(UserPermission.CENTERS)
@limiter.limit("20 per hour")
def upload_photo(center_id: int):
    """Upload a photo and attach it to a center."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    back = url_for("centers.detail", center_id=center_id)
    files = request.files.getlist("file")
    if not files or all(not f.filename for f in files):
        flash("Aucun fichier sélectionné.", "warning")
        return redirect(back)

    description = request.form.get("description", "").strip() or None
    photo_exts = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
    added = 0
    upload_errors: list[str] = []

    for file in files:
        if not file.filename:
            continue

        safe_name = secure_filename(file.filename)
        if not safe_name:
            upload_errors.append(f"« {file.filename} » : nom de fichier invalide.")
            continue

        ext = os.path.splitext(safe_name)[1].lower()
        if ext not in photo_exts:
            upload_errors.append(f"« {file.filename} » : extension non autorisée.")
            continue

        data = file.read()
        if len(data) > 10 * 1024 * 1024:
            upload_errors.append(f"« {file.filename} » : dépasse la limite de 10 Mo.")
            continue

        mime_type = _detect_mime(data)
        if mime_type not in {"image/jpeg", "image/png", "image/gif", "image/webp"}:
            upload_errors.append(f"« {file.filename} » : type de fichier non autorisé.")
            continue

        slug = (
            re.sub(r"[^a-z0-9]+", "-", os.path.splitext(safe_name)[0].lower()).strip("-")[:40]
            or "photo"
        )
        unique = secrets.token_hex(4)
        stored_name = f"{date.today().isoformat()}_center_{center_id}_{slug}-{unique}{ext}"

        doc = Document(
            original_filename=file.filename,
            stored_filename=stored_name,
            type=DocumentType.PHOTO.value,
            category="center",
            mime_type=mime_type,
            size_bytes=len(data),
            uploaded_by_id=current_user.id,
            description=description,
        )
        db.session.add(doc)
        db.session.flush()
        db.session.execute(
            center_documents.insert().values(center_id=center_id, document_id=doc.id)
        )

        drive_uploaded = False
        if current_app.config.get("GOOGLE_SHARED_DRIVE_ID"):
            try:
                from app.services.drive import DriveService

                file_id, web_link = DriveService.from_db().upload_file(
                    data, file.filename, doc.mime_type, DocumentType.PHOTO.value
                )
                doc.drive_file_id = file_id
                doc.drive_web_link = web_link
                drive_uploaded = True
            except Exception as exc:
                logger.warning("Drive upload failed for center photo: %s", exc)

        if not drive_uploaded:
            subdir = os.path.join(current_app.config["UPLOAD_FOLDER"], "photos")
            os.makedirs(subdir, exist_ok=True)
            with open(os.path.join(subdir, stored_name), "wb") as fh:
                fh.write(data)

        added += 1

    db.session.commit()
    if added:
        msg = f"{added} photo{'s' if added > 1 else ''} ajoutée{'s' if added > 1 else ''}."
        flash(msg, "success")
    for e in upload_errors:
        flash(e, "danger")
    return redirect(back)


@bp.route("/<int:center_id>/photos/<int:document_id>/detach", methods=["POST"])
@bureau_required
def detach_photo(center_id: int, document_id: int):
    """Remove the link between a photo and a center (keeps the file)."""
    db.session.execute(
        center_documents.delete().where(
            center_documents.c.center_id == center_id,
            center_documents.c.document_id == document_id,
        )
    )
    db.session.commit()
    flash("Photo détachée.", "info")
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Create and edit — bureau only
# ---------------------------------------------------------------------------


@bp.route("/new", methods=["GET", "POST"])
@permission_required(UserPermission.CENTERS)
def create():
    """Create a new center record."""
    form = CenterForm()
    if form.validate_on_submit():
        center = Center(
            name=form.name.data.strip(),
            address=(form.address.data or "").strip() or None,
            city=form.city.data.strip(),
            zip_code=form.zip_code.data.strip(),
            status=form.status.data,
            pathology=form.pathology.data or None,
            target_audience=form.target_audience.data or None,
            latitude=form.latitude.data,
            longitude=form.longitude.data,
            opening_hours=(form.opening_hours.data or "").strip() or None,
            blog_link=(form.blog_link.data or "").strip() or None,
            notes=(form.notes.data or "").strip() or None,
        )

        if not center.latitude and not center.longitude and center.city and center.zip_code:
            lat, lng = geocode_address(center.address or "", center.city, center.zip_code)
            center.latitude = lat
            center.longitude = lng

        db.session.add(center)
        db.session.commit()
        flash(f"Centre « {center.name} » créé.", "success")
        return redirect(url_for("centers.detail", center_id=center.id))
    return render_template("centers/form.html", form=form, title="Nouveau centre")


@bp.route("/<int:center_id>/edit", methods=["GET", "POST"])
@permission_required(UserPermission.CENTERS)
def edit(center_id: int):
    """Edit an existing center record."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    form = CenterForm(obj=center)
    if form.validate_on_submit():
        # Compare against the current values BEFORE overwriting them.
        new_address = (form.address.data or "").strip() or None
        new_city = form.city.data.strip()
        new_zip = form.zip_code.data.strip()
        addr_changed = (
            center.address != new_address or center.city != new_city or center.zip_code != new_zip
        )

        center.name = form.name.data.strip()
        center.address = new_address
        center.city = new_city
        center.zip_code = new_zip
        # SelectField choices+default : data ∈ choices après validation.
        # MD-4(2) : construction explicite de l'enum — StrEnum + values_callable,
        # écriture DB identique à la str d'origine.
        assert form.status.data is not None
        center.status = CenterStatus(form.status.data)
        center.pathology = form.pathology.data or None
        center.target_audience = form.target_audience.data or None
        center.opening_hours = (form.opening_hours.data or "").strip() or None
        center.blog_link = (form.blog_link.data or "").strip() or None
        center.notes = (form.notes.data or "").strip() or None

        # Keep the submitted coordinates unless the address changed.
        center.latitude = form.latitude.data if form.latitude.data is not None else None
        center.longitude = form.longitude.data if form.longitude.data is not None else None

        # Re-geocode when the address changed, or when coordinates are missing.
        needs_geocode = addr_changed or (center.latitude is None and center.longitude is None)
        if needs_geocode and center.city and center.zip_code:
            lat, lng = geocode_address(center.address or "", center.city, center.zip_code)
            center.latitude = lat
            center.longitude = lng

        db.session.commit()
        flash("Centre mis à jour.", "success")
        return redirect(url_for("centers.detail", center_id=center.id))
    return render_template(
        "centers/form.html", form=form, title="Modifier le centre", center=center
    )


# ---------------------------------------------------------------------------
# Contact management — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/contacts", methods=["POST"])
@permission_required(UserPermission.CENTERS)
def add_contact(center_id: int):
    """Add a contact person to the center."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    form = CenterContactForm()
    if form.validate_on_submit():
        contact = CenterContact(
            center_id=center_id,
            name=form.name.data.strip(),
            role=(form.role.data or "").strip() or None,
            email=(form.email.data or "").strip().lower() or None,
            phone=(form.phone.data or "").strip() or None,
        )
        db.session.add(contact)
        db.session.commit()
        flash(f"Contact « {contact.name} » ajouté.", "success")
    else:
        for errors in form.errors.values():
            for e in errors:
                flash(e, "danger")
    return redirect(url_for("centers.detail", center_id=center_id))


@bp.route("/<int:center_id>/contacts/<int:contact_id>/delete", methods=["POST"])
@permission_required(UserPermission.CENTERS)
def delete_contact(center_id: int, contact_id: int):
    """Delete a contact person from the center."""
    contact = db.session.get(CenterContact, contact_id)
    if contact is None or contact.center_id != center_id:
        abort(404)
    db.session.delete(contact)
    db.session.commit()
    flash(f"Contact « {contact.name} » supprimé.", "success")
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Breakdown reporting — any logged-in member
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/breakdown", methods=["POST"])
@permission_required(UserPermission.CENTERS)
@limiter.limit("5 per hour")
def report_breakdown(center_id: int):
    """Report a machine breakdown at a center — creates an open Task."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    form = BreakdownReportForm()
    if not form.validate_on_submit():
        for errors in form.errors.values():
            for e in errors:
                flash(e, "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    task = Task(
        title=f"Panne signalée — {center.name}",
        description=form.description.data.strip(),
        status=TaskStatus.OPEN,
        priority=form.priority.data,
        created_by_id=current_user.id,
        source=TaskSource.CENTER_BREAKDOWN,
        source_center_id=center_id,
    )
    db.session.add(task)
    db.session.commit()
    flash(
        f"Panne signalée (tâche #{task.id} créée). Le bureau a été notifié.",
        "success",
    )
    from app.tasks.centers import notify_bureau_breakdown

    notify_bureau_breakdown.delay(task.id, current_user.full_name)
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Feedback token generation — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/feedback-link", methods=["POST"])
@bureau_required
def generate_feedback_link(center_id: int):
    """Generate (or regenerate) a permanent token-based URL for public feedback submission.

    Overwrites any existing token for this center, invalidating the previous link.
    """
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    center.feedback_token = secrets.token_urlsafe(32)
    db.session.commit()

    link = url_for("centers.submit_feedback", token=center.feedback_token, _external=True)
    flash(f"Lien de témoignage (permanent) : {link}", "info")
    return redirect(url_for("centers.detail", center_id=center_id))


@bp.route("/<int:center_id>/breakdown-link", methods=["POST"])
@bureau_required
def generate_breakdown_link(center_id: int):
    """Generate (or regenerate) a permanent token-based URL for public breakdown reporting."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    center.breakdown_token = secrets.token_urlsafe(32)
    db.session.commit()

    link = url_for("machines.public_breakdown", token=center.breakdown_token, _external=True)
    flash(f"Lien de signalement de panne (permanent) : {link}", "info")
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Public feedback submission — no auth, DB token + rate limit
# ---------------------------------------------------------------------------


@bp.route("/feedback/<token>", methods=["GET", "POST"])
@limiter.limit("5 per hour", key_func=token_route_limiter_key)
def submit_feedback(token: str):
    """Public feedback form, identified by a permanent DB-stored token.

    The token must match a center's feedback_token.
    A honeypot field silently discards bot submissions.
    """
    center = db.session.scalars(db.select(Center).where(Center.feedback_token == token)).first()
    if center is None:
        abort(403)

    form = FeedbackForm()

    if request.method == "POST":
        # Honeypot check — silently accept but discard if filled
        if form.website.data:
            logger.warning("Honeypot triggered on feedback form center=%d", center.id)
            flash("Merci pour votre témoignage !", "success")
            return redirect(url_for("centers.feedback_thanks"))

        if form.validate_on_submit():
            rating_raw = form.rating.data
            rating = int(rating_raw) if rating_raw else None
            feedback = CenterFeedback(
                center_id=center.id,
                submitted_by=form.submitted_by.data.strip(),
                content=form.content.data.strip(),
                rating=rating,
                submitted_at=datetime.now(UTC),
            )
            db.session.add(feedback)
            db.session.commit()
            flash("Merci pour votre témoignage ! Il sera publié après modération.", "success")
            return redirect(url_for("centers.feedback_thanks"))

    return render_template("centers/feedback_form.html", center=center, form=form, token=token)


@bp.route("/feedback/merci")
def feedback_thanks():
    """Thank-you page after submitting feedback."""
    return render_template("centers/feedback_thanks.html")


# ---------------------------------------------------------------------------
# Guestbook — logged-in users
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/guestbook")
@permission_required(UserPermission.CENTERS)
def guestbook(center_id: int):
    """Show published feedbacks for a center."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)

    published = db.session.scalars(
        db.select(CenterFeedback)
        .where(
            CenterFeedback.center_id == center_id,
            CenterFeedback.is_published.is_(True),
            CenterFeedback.deleted_at.is_(None),
        )
        .order_by(CenterFeedback.published_at.desc())
    ).all()

    return render_template("centers/guestbook.html", center=center, feedbacks=published)


# ---------------------------------------------------------------------------
# Feedback moderation — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/feedbacks/<int:fb_id>/publish", methods=["POST"])
@bureau_required
def publish_feedback(center_id: int, fb_id: int):
    """Publish a pending feedback entry."""
    fb = db.session.get(CenterFeedback, fb_id)
    if fb is None or fb.center_id != center_id:
        abort(404)
    fb.is_published = True
    fb.published_by_id = current_user.id
    fb.published_at = datetime.now(UTC)
    db.session.commit()
    flash("Témoignage publié.", "success")
    return redirect(request.referrer or url_for("centers.detail", center_id=center_id))


@bp.route("/<int:center_id>/feedbacks/<int:fb_id>/unpublish", methods=["POST"])
@bureau_required
def unpublish_feedback(center_id: int, fb_id: int):
    """Unpublish a feedback entry."""
    fb = db.session.get(CenterFeedback, fb_id)
    if fb is None or fb.center_id != center_id:
        abort(404)
    fb.is_published = False
    fb.published_by_id = None
    fb.published_at = None
    db.session.commit()
    flash("Témoignage retiré de la publication.", "success")
    return redirect(request.referrer or url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Delete center — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/qr.svg")
@permission_required(UserPermission.CENTERS)
def qr_svg(center_id: int):
    """Return a QR code SVG pointing to the center's public feedback form."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)
    if not center.feedback_token:
        flash("Générez d'abord un lien de témoignage.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))
    feedback_url = url_for("centers.submit_feedback", token=center.feedback_token, _external=True)
    return Response(_make_qr_svg(feedback_url), mimetype="image/svg+xml")


@bp.route("/<int:center_id>/breakdown-qr.svg")
@permission_required(UserPermission.CENTERS)
def breakdown_qr_svg(center_id: int):
    """Return a QR code SVG pointing to the center's public breakdown form."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)
    if not center.breakdown_token:
        flash("Générez d'abord un lien de signalement de panne.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))
    breakdown_url = url_for(
        "machines.public_breakdown", token=center.breakdown_token, _external=True
    )
    return Response(_make_qr_svg(breakdown_url), mimetype="image/svg+xml")


# ---------------------------------------------------------------------------
# Delete center — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/delete", methods=["POST"])
@bureau_required
def delete(center_id: int):
    """Delete a center and all its related records."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)
    name = center.name
    db.session.delete(center)
    db.session.commit()
    flash(f"Centre « {name} » supprimé.", "success")
    return redirect(url_for("centers.list_centers"))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _verify_captcha() -> str | None:
    """Validate the math captcha submitted in the installation request form.

    Returns an error message string on failure, or None on success.
    Checks HMAC integrity and rejects tokens older than _CAPTCHA_TTL seconds.
    """
    import time

    a_str = request.form.get("captcha_a", "")
    b_str = request.form.get("captcha_b", "")
    ts_str = request.form.get("captcha_ts", "")
    token = request.form.get("captcha_token", "")
    answer = request.form.get("captcha_answer", "").strip()

    _invalid = "Données de vérification invalides. Veuillez recharger la page."

    try:
        a, b, ts = int(a_str), int(b_str), int(ts_str)
    except ValueError:
        return _invalid

    if time.time() - ts > _CAPTCHA_TTL:
        return "Le formulaire a expiré. Veuillez recharger la page."

    expected_token = _captcha_token(a, b, ts)
    if not _hmac.compare_digest(token, expected_token):
        return _invalid

    try:
        if int(answer) != a + b:
            return "Réponse incorrecte à la question de vérification."
    except ValueError:
        return "Réponse incorrecte à la question de vérification."

    return None


def _alert_bureau_installation_request(req) -> None:  # type: ignore[annotation-unchecked]
    """Email all bureau members about a new public installation request (best-effort)."""
    from app.models.user import User, UserRole
    from app.services.mailer import send_installation_request_email

    bureau_users = db.session.scalars(db.select(User).where(User.role == UserRole.BUREAU)).all()
    portal_url = url_for("centers.list_requests", _external=True)
    for bu in bureau_users:
        if not bu.email:
            continue
        try:
            send_installation_request_email(
                to_email=bu.email,
                full_name=bu.full_name,
                center_name=req.center_name,
                contact_name=req.contact_name,
                contact_email=req.contact_email,
                city=req.city,
                portal_url=portal_url,
            )
        except Exception:
            logger.exception("Failed to send installation request alert to %s", bu.email)


def _alert_bureau_breakdown(task: "Task", center: "Center") -> None:  # type: ignore[name-defined]
    """Email all bureau members about a new breakdown task (best-effort)."""
    from app.models.user import User, UserRole
    from app.services.mailer import send_breakdown_alert_email

    bureau_users = db.session.scalars(db.select(User).where(User.role == UserRole.BUREAU)).all()
    portal_url = url_for("tasks.detail", task_id=task.id, _external=True)
    for bu in bureau_users:
        if not bu.email:
            continue
        try:
            send_breakdown_alert_email(
                to_email=bu.email,
                full_name=bu.full_name,
                center_name=center.name,
                description=task.description or "",
                reporter_name=current_user.full_name,
                portal_url=portal_url,
            )
        except Exception:
            logger.exception("Failed to send breakdown alert to %s", bu.email)


def _make_qr_svg(url: str) -> bytes:
    """Return a QR code as SVG bytes for the given URL."""
    import qrcode
    import qrcode.image.svg as qrsvg

    factory = qrsvg.SvgPathImage
    img = qrcode.make(url, image_factory=factory, box_size=8, border=2)
    buf = __import__("io").BytesIO()
    img.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Affiche (printable poster) — QR codes for breakdown + guestbook
# ---------------------------------------------------------------------------


def _ensure_center_feedback_token(center: Center) -> str:
    """Return the center's permanent feedback token, generating it once if absent.

    Never regenerates an existing token: that would invalidate posters already
    printed and stuck on the machine.
    """
    token = center.feedback_token
    if not token:
        token = secrets.token_urlsafe(32)
        center.feedback_token = token
        db.session.commit()
    return token


def _ensure_center_breakdown_token(center: Center) -> str:
    """Return the center's permanent breakdown token, generating it once if absent."""
    token = center.breakdown_token
    if not token:
        token = secrets.token_urlsafe(32)
        center.breakdown_token = token
        db.session.commit()
    return token


def _render_affiche_html(center: Center) -> str:
    """Render the printable poster HTML for a center (ensures both tokens exist)."""
    breakdown_url = url_for(
        "machines.public_breakdown", token=_ensure_center_breakdown_token(center), _external=True
    )
    feedback_url = url_for(
        "centers.submit_feedback", token=_ensure_center_feedback_token(center), _external=True
    )
    return render_template(
        "centers/affiche.html",
        center=center,
        breakdown_qr=base64.b64encode(_make_qr_svg(breakdown_url)).decode("ascii"),
        feedback_qr=base64.b64encode(_make_qr_svg(feedback_url)).decode("ascii"),
        breakdown_url=breakdown_url,
        feedback_url=feedback_url,
    )


def _render_affiche_pdf(center: Center) -> bytes:
    """Render the printable poster PDF for a center.

    Raises if WeasyPrint is unavailable — see ``_render_convention_pdf`` for why
    no silent HTML fallback happens here.
    """
    from weasyprint import HTML as WP

    return WP(string=_render_affiche_html(center)).write_pdf()


@bp.route("/<int:center_id>/affiche.pdf")
@bureau_required
def affiche_pdf(center_id: int):
    """Generate and serve the printable center poster as PDF."""
    center = db.session.get(Center, center_id)
    if center is None:
        abort(404)
    try:
        pdf = _render_affiche_pdf(center)
    except Exception:
        logger.exception("Failed to render affiche PDF for center %d", center_id)
        flash("Échec de la génération de l'affiche.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))
    safe = _safe_filename(center.name)
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="affiche_{safe}.pdf"'},
    )


@bp.route("/<int:center_id>/send-documents", methods=["POST"])
@bureau_required
def send_documents(center_id: int):
    """Email selected documents (convention/guide/affiche) to the center's contacts."""
    center = _center_with_convention_data(center_id)
    if center is None:
        abort(404)

    include_convention = request.form.get("include_convention") == "on"
    include_guide = request.form.get("include_guide") == "on"
    include_affiche = request.form.get("include_affiche") == "on"

    if not (include_convention or include_guide or include_affiche):
        flash("Sélectionnez au moins un document à envoyer.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))

    attachments: list[tuple[str, bytes]] = []
    doc_labels: list[str] = []
    safe = _safe_filename(center.name)

    if include_convention:
        if not center.active_installations:
            flash("Convention non envoyée : aucune machine installée.", "warning")
        else:
            try:
                attachments.append((f"convention_{safe}.pdf", _render_convention_pdf(center)))
                doc_labels.append("la convention de prêt")
            except Exception:
                logger.exception("Failed to render convention PDF for email, center %d", center_id)
                flash("Échec de la génération de la convention — non envoyée.", "danger")

    if include_guide:
        guide_path = os.path.join(current_app.root_path, "assets", "guide-accueil-flipper.pdf")
        try:
            with open(guide_path, "rb") as fh:
                attachments.append(("guide-accueil-flipper.pdf", fh.read()))
            doc_labels.append("le guide d'accueil")
        except OSError:
            logger.exception("Guide file missing at %s", guide_path)
            flash("Guide non envoyé : fichier introuvable sur le serveur.", "danger")

    if include_affiche:
        try:
            attachments.append((f"affiche_{safe}.pdf", _render_affiche_pdf(center)))
            doc_labels.append("l'affiche à imprimer")
        except Exception:
            logger.exception("Failed to render affiche PDF for email, center %d", center_id)
            flash("Échec de la génération de l'affiche — non envoyée.", "danger")

    if not attachments:
        flash("Aucun document n'a pu être préparé pour l'envoi.", "danger")
        return redirect(url_for("centers.detail", center_id=center_id))

    contacts_with_email = [c for c in center.contacts if c.email]
    if not contacts_with_email:
        flash("Aucun contact avec email pour ce centre — impossible d'envoyer.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))

    from app.services.mailer import send_center_documents_email

    sent = 0
    for contact in contacts_with_email:
        try:
            # contact.email filtré non-None à la construction de contacts_with_email.
            assert contact.email is not None
            if send_center_documents_email(
                to_email=contact.email,
                contact_name=contact.name,
                center_name=center.name,
                doc_labels=doc_labels,
                attachments=attachments,
            ):
                sent += 1
        except Exception:
            logger.exception("Failed to send documents email to %s", contact.email)

    if sent:
        flash(f"Documents envoyés à {sent} contact(s).", "success")
    else:
        flash("Échec de l'envoi — vérifiez la configuration email.", "danger")
    return redirect(url_for("centers.detail", center_id=center_id))


# ---------------------------------------------------------------------------
# Public installation request — no auth, rate limited
# ---------------------------------------------------------------------------


_CAPTCHA_TTL = 30 * 60  # seconds


def _captcha_token(a: int, b: int, ts: int) -> str:
    """HMAC-sign the captcha challenge including a timestamp to prevent replay attacks."""
    key = current_app.secret_key
    if not key:
        raise RuntimeError("SECRET_KEY is not set.")
    if isinstance(key, str):
        key = key.encode()
    msg = f"{a},{b},{ts}".encode()
    return _hmac.new(key, msg, hashlib.sha256).hexdigest()


@bp.route("/request-installation", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def request_installation():
    """Public page for centers to request machine installation.

    After a successful submission the user is redirected back to this same URL
    with ?merci=1 so the confirmation is shown without leaving the domain.
    """
    import time
    from datetime import timedelta

    from app.models.center import InstallationRequest

    # Show the confirmation card when the user just submitted
    if request.args.get("merci"):
        return render_template("centers/request_installation.html", submitted=True)

    form = InstallationRequestForm()

    if request.method == "POST":
        # Honeypot check — silently redirect to confirm
        if form.website.data:
            logger.warning("Honeypot triggered on installation request form")
            return redirect(url_for("centers.request_installation", merci=1))

        # Math captcha verification
        captcha_error = _verify_captcha()
        if captcha_error:
            flash(captcha_error, "danger")
            ts = int(time.time())
            captcha_a = secrets.randbelow(9) + 1
            captcha_b = secrets.randbelow(9) + 1
            return render_template(
                "centers/request_installation.html",
                form=form,
                captcha_a=captcha_a,
                captcha_b=captcha_b,
                captcha_ts=ts,
                captcha_token=_captcha_token(captcha_a, captcha_b, ts),
            )

        if form.validate_on_submit():
            email = form.contact_email.data.strip().lower()
            center_name = form.center_name.data.strip()

            # Deduplication: reject duplicate pending request within the last hour
            cutoff = datetime.now(UTC) - timedelta(hours=1)
            duplicate = db.session.scalars(
                db.select(InstallationRequest).where(
                    InstallationRequest.contact_email == email,
                    InstallationRequest.center_name == center_name,
                    InstallationRequest.status == "pending",
                    InstallationRequest.created_at >= cutoff,
                )
            ).first()
            if duplicate:
                # Silent redirect — avoids leaking info about existing submissions
                return redirect(url_for("centers.request_installation", merci=1))

            req = InstallationRequest(
                center_name=center_name,
                address=(form.address.data or "").strip() or None,
                city=form.city.data.strip(),
                zip_code=form.zip_code.data.strip(),
                contact_name=form.contact_name.data.strip(),
                contact_role=(form.contact_role.data or "").strip() or None,
                contact_email=email,
                contact_phone=(form.contact_phone.data or "").strip() or None,
                opening_hours=(form.opening_hours.data or "").strip() or None,
                motivation=form.motivation.data.strip(),
                status="pending",
                created_at=datetime.now(UTC),
            )
            db.session.add(req)
            db.session.commit()
            from app.tasks.centers import notify_bureau_installation_request

            notify_bureau_installation_request.delay(req.id)
            return redirect(url_for("centers.request_installation", merci=1))

    ts = int(time.time())
    captcha_a = secrets.randbelow(9) + 1
    captcha_b = secrets.randbelow(9) + 1
    return render_template(
        "centers/request_installation.html",
        form=form,
        captcha_a=captcha_a,
        captcha_b=captcha_b,
        captcha_ts=ts,
        captcha_token=_captcha_token(captcha_a, captcha_b, ts),
    )


# ---------------------------------------------------------------------------
# Installation requests management — centers permission
# ---------------------------------------------------------------------------


@bp.route("/requests")
@permission_required(UserPermission.CENTERS)
def list_requests():
    """List all installation requests."""
    from app.models.center import InstallationRequest

    status_filter = request.args.get("status", "pending").strip()

    stmt = db.select(InstallationRequest).order_by(InstallationRequest.created_at.desc())
    if status_filter:
        stmt = stmt.where(InstallationRequest.status == status_filter)

    requests_list = db.session.scalars(stmt).all()

    return render_template(
        "centers/requests_list.html", requests=requests_list, status=status_filter
    )


@bp.route("/requests/<int:request_id>/approve", methods=["GET", "POST"])
@permission_required(UserPermission.CENTERS)
def approve_request(request_id: int):
    """Approve installation request, create center + contact."""
    from app.models.center import InstallationRequest

    req = db.session.get(InstallationRequest, request_id)
    if req is None:
        abort(404)
    if req.status != "pending":
        flash("Cette demande a déjà été traitée.", "warning")
        return redirect(url_for("centers.list_requests"))

    form = CenterForm()

    if request.method == "GET":
        # Pre-fill form with request data
        form.name.data = req.center_name
        form.address.data = req.address
        form.city.data = req.city
        form.zip_code.data = req.zip_code
        form.opening_hours.data = req.opening_hours
        form.status.data = CenterStatus.PROSPECT.value

    if form.validate_on_submit():
        # Create Center
        center = Center(
            name=form.name.data.strip(),
            address=(form.address.data or "").strip() or None,
            city=form.city.data.strip(),
            zip_code=form.zip_code.data.strip(),
            status=form.status.data,
            opening_hours=(form.opening_hours.data or "").strip() or None,
            blog_link=(form.blog_link.data or "").strip() or None,
            notes=(form.notes.data or "").strip() or None,
        )

        if center.city and center.zip_code:
            lat, lng = geocode_address(center.address or "", center.city, center.zip_code)
            center.latitude = lat
            center.longitude = lng

        db.session.add(center)
        db.session.flush()

        # Create Contact
        contact = CenterContact(
            center_id=center.id,
            name=req.contact_name,
            role=req.contact_role,
            email=req.contact_email,
            phone=req.contact_phone,
        )
        db.session.add(contact)

        # Update Request
        req.status = "approved"
        req.processed_at = datetime.now(UTC)
        req.processed_by_id = current_user.id
        req.created_center_id = center.id

        db.session.commit()
        flash(f"Le centre « {center.name} » et son contact ont été créés.", "success")
        return redirect(url_for("centers.detail", center_id=center.id))

    return render_template("centers/approve_request.html", form=form, req=req)


@bp.route("/requests/<int:request_id>/reject", methods=["POST"])
@permission_required(UserPermission.CENTERS)
def reject_request(request_id: int):
    """Reject/ignore installation request."""
    from app.models.center import InstallationRequest

    req = db.session.get(InstallationRequest, request_id)
    if req is None:
        abort(404)
    if req.status != "pending":
        flash("Cette demande a déjà été traitée.", "warning")
        return redirect(url_for("centers.list_requests"))

    req.status = "rejected"
    req.processed_at = datetime.now(UTC)
    req.processed_by_id = current_user.id
    db.session.commit()

    flash("La demande a été rejetée.", "info")
    return redirect(url_for("centers.list_requests"))


# ---------------------------------------------------------------------------
# Signing requests — bureau creates, center submits via public token link
# ---------------------------------------------------------------------------


@bp.route("/<int:center_id>/signing-requests", methods=["POST"])
@permission_required(UserPermission.CENTERS)
def create_signing_request(center_id: int):
    """Send a document to center contacts for signature."""
    center = db.session.get(
        Center,
        center_id,
        options=[selectinload(Center.contacts)],
    )
    if center is None:
        abort(404)

    document_id = request.form.get("document_id", type=int)
    if not document_id:
        flash("Veuillez sélectionner un document à envoyer.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))

    doc = db.session.get(Document, document_id)
    if doc is None:
        abort(404)

    token = secrets.token_urlsafe(32)
    signing_req = SigningRequest(
        center_id=center_id,
        document_id=document_id,
        token=token,
        status=SigningStatus.PENDING,
        sent_by_id=current_user.id,
    )
    db.session.add(signing_req)
    db.session.commit()

    from app.tasks.utils import public_url

    signing_url = public_url("centers.sign_document", token=token)
    contacts_with_email = [c for c in center.contacts if c.email]

    if contacts_with_email:
        from app.services.mailer import send_signing_request_email

        for contact in contacts_with_email:
            try:
                # contact.email filtré non-None à la construction de contacts_with_email.
                assert contact.email is not None
                send_signing_request_email(
                    to_email=contact.email,
                    contact_name=contact.name,
                    center_name=center.name,
                    document_name=doc.original_filename,
                    signing_url=signing_url,
                )
            except Exception:
                logger.exception("Failed to send signing request email to %s", contact.email)
        flash(
            f"Demande de signature envoyée à {len(contacts_with_email)} contact(s). "
            f"Lien : {signing_url}",
            "success",
        )
    else:
        flash(
            f"Demande créée. Aucun contact email — lien à transmettre manuellement : {signing_url}",
            "warning",
        )

    return redirect(url_for("centers.detail", center_id=center_id))


@bp.route("/<int:center_id>/signing-requests/<int:req_id>/cancel", methods=["POST"])
@permission_required(UserPermission.CENTERS)
def cancel_signing_request(center_id: int, req_id: int):
    """Cancel a pending signing request."""
    req = db.session.get(SigningRequest, req_id)
    if req is None or req.center_id != center_id:
        abort(404)
    if req.status != SigningStatus.PENDING:
        flash("Cette demande n'est plus en attente.", "warning")
        return redirect(url_for("centers.detail", center_id=center_id))
    req.status = SigningStatus.CANCELLED
    db.session.commit()
    flash("Demande de signature annulée.", "info")
    return redirect(url_for("centers.detail", center_id=center_id))


def _doc_is_pdf(doc: Document) -> bool:
    """True si le document est un PDF consultable et signable électroniquement."""
    if doc.mime_type == "application/pdf":
        return True
    return os.path.splitext(doc.original_filename or "")[1].lower() == ".pdf"


def _data_uri(png: bytes) -> str:
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _document_bytes(doc: Document) -> bytes:
    """Lit le contenu d'un document depuis Drive (si lié) ou le disque local."""
    if doc.drive_file_id:
        from app.services.drive import DriveService

        return DriveService.from_db().download_file(doc.drive_file_id)
    file_path = os.path.join(current_app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
    real_path = os.path.realpath(file_path)
    upload_folder = os.path.realpath(current_app.config["UPLOAD_FOLDER"])
    if not real_path.startswith(upload_folder + os.sep):
        abort(403)
    if not os.path.isfile(file_path):
        abort(404)
    with open(file_path, "rb") as fh:
        return fh.read()


def _serve_token_document(doc: Document, *, inline: bool) -> Response:
    """Sert un document autorisé par le token de signature (viewer ou dl)."""
    from flask import send_file

    disposition = "inline" if inline else "attachment"
    if doc.drive_file_id:
        try:
            data = _document_bytes(doc)
        except Exception:
            logger.exception("Drive proxy failed for document %d", doc.id)
            abort(502)
        # Content-Type dérivé du nom de fichier serveur, jamais de
        # doc.mime_type (des lignes héritées peuvent porter la claim client).
        return Response(
            data,
            mimetype=mimetypes.guess_type(doc.stored_filename)[0] or "application/octet-stream",
            headers={
                "Content-Disposition": f'{disposition}; filename="{doc.original_filename}"',
                "Cache-Control": "private, no-store",
            },
        )

    file_path = os.path.join(current_app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
    real_path = os.path.realpath(file_path)
    upload_folder = os.path.realpath(current_app.config["UPLOAD_FOLDER"])
    if not real_path.startswith(upload_folder + os.sep):
        abort(403)
    if not os.path.isfile(file_path):
        abort(404)
    response = send_file(file_path, download_name=doc.original_filename, as_attachment=not inline)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _render_sign_page(req: SigningRequest, center: Center, token: str, *, error: str | None = None):
    """Rend la page de signature (état en attente ou déjà signé), avec erreur."""
    from app.services.signature import format_fr_date

    if error:
        flash(error, "danger")
    doc = req.document
    is_pdf = doc is not None and _doc_is_pdf(doc)
    signed_date_fr = None
    if req.status == SigningStatus.COMPLETED and req.submitted_at is not None:
        signed_date_fr = format_fr_date(req.submitted_at.date())
    return render_template(
        "centers/sign_request.html",
        req=req,
        center=center,
        token=token,
        is_pdf=is_pdf,
        # Pas de PDF consultable → signature électronique impossible :
        # seul le scan reste (spec §7).
        scan_only=not is_pdf,
        signed_date_fr=signed_date_fr,
    )


def _store_signed_document(
    center: Center, stored_name: str, original_filename: str, data: bytes, description: str
) -> Document:
    """Crée le Document « convention signée » (Drive optionnel, sinon disque)."""
    signed_doc = Document(
        original_filename=original_filename,
        stored_filename=stored_name,
        type=DocumentType.CONTRACT.value,
        category="convention_signee",
        mime_type="application/pdf",
        size_bytes=len(data),
        description=description,
    )
    db.session.add(signed_doc)
    db.session.flush()

    drive_uploaded = False
    if current_app.config.get("GOOGLE_SHARED_DRIVE_ID"):
        try:
            from app.services.drive import DriveService

            file_id, web_link = DriveService.from_db().upload_file(
                data, original_filename, "application/pdf", DocumentType.CONTRACT.value
            )
            signed_doc.drive_file_id = file_id
            signed_doc.drive_web_link = web_link
            drive_uploaded = True
        except Exception as exc:
            logger.warning("Drive upload failed for signed document: %s", exc)

    if not drive_uploaded:
        subdir = os.path.join(current_app.config["UPLOAD_FOLDER"], "contracts")
        os.makedirs(subdir, exist_ok=True)
        with open(os.path.join(subdir, stored_name), "wb") as fh:
            fh.write(data)
    return signed_doc


def _complete_signing_with_scan(req: SigningRequest, center: Center, token: str):
    """§7 — Repli scan : upload du PDF signé (comportement existant inchangé)."""
    submitter_name = request.form.get("submitter_name", "").strip()
    notes = request.form.get("notes", "").strip() or None
    file = request.files["signed_file"]  # présent avec filename (vérifié appelant)

    if not submitter_name:
        return _render_sign_page(req, center, token, error="Veuillez indiquer votre nom.")

    safe_name = secure_filename(file.filename)
    if not safe_name:
        return _render_sign_page(req, center, token, error="Nom de fichier invalide.")

    ext = os.path.splitext(safe_name)[1].lower()
    if ext != ".pdf":
        return _render_sign_page(
            req, center, token, error="Seuls les fichiers PDF sont acceptés pour le document signé."
        )

    data = file.read()
    if data[:4] != b"%PDF":
        return _render_sign_page(
            req, center, token, error="Contenu du fichier invalide — un PDF valide est requis."
        )

    if len(data) > _CONVENTION_MAX_BYTES:
        return _render_sign_page(req, center, token, error="Le fichier dépasse la limite de 20 Mo.")

    slug = (
        re.sub(r"[^a-z0-9]+", "-", os.path.splitext(safe_name)[0].lower()).strip("-")[:40]
        or "signe"
    )
    stored_name = f"{date.today().isoformat()}_contract_signe_{slug}-{secrets.token_hex(4)}{ext}"
    signed_doc = _store_signed_document(
        center,
        stored_name,
        file.filename,
        data,
        f"Convention signée — {center.name}",
    )

    req.signed_document_id = signed_doc.id
    req.signature_method = SignatureMethod.SCAN.value
    req.status = SigningStatus.COMPLETED
    req.submitted_at = datetime.now(UTC)
    req.submitter_name = submitter_name
    req.notes = notes
    db.session.commit()

    portal_url = url_for("centers.detail", center_id=center.id, _external=True)
    _notify_bureau_signing_completed(center, submitter_name, portal_url)
    return redirect(url_for("centers.sign_document", token=token))


def _complete_signing_electronically(req: SigningRequest, center: Center, token: str):
    """§2-§5 — Signature électronique : image tracée/importée → PDF signé."""
    from app.services.signature import (
        SignatureImageError,
        SignatureStampError,
        format_fr_date,
        normalize_signature_image,
        parse_signature_data_uri,
        stamp_last_page,
    )

    submitter_name = request.form.get("submitter_name", "").strip()
    notes = request.form.get("notes", "").strip() or None

    if not submitter_name:
        return _render_sign_page(req, center, token, error="Veuillez indiquer votre nom.")
    if not request.form.get("consent"):
        return _render_sign_page(
            req, center, token, error="Vous devez accepter la convention pour signer."
        )
    method = request.form.get("signature_method", "")
    if method not in (SignatureMethod.DRAWN.value, SignatureMethod.IMPORTED.value):
        return _render_sign_page(req, center, token, error="Méthode de signature invalide.")

    doc = req.document
    if doc is None or not _doc_is_pdf(doc):
        return _render_sign_page(
            req,
            center,
            token,
            error=(
                "La signature électronique n'est pas disponible pour ce document — "
                "utilisez « Autre méthode — envoyer un scan » (PDF)."
            ),
        )

    try:
        sig_png = normalize_signature_image(
            parse_signature_data_uri(request.form.get("signature_data", ""))
        )
    except SignatureImageError as exc:
        return _render_sign_page(req, center, token, error=str(exc))

    date_fr = format_fr_date(date.today())
    attribution = f"{submitter_name} — {date_fr} — signature électronique"
    try:
        if doc.category == "convention_generee":
            # §4 re-rendu : le template suit, signature dans l'encadré
            # « Pour le Bénéficiaire » (fidelité assumée : état du centre
            # au moment de la signature).
            full_center = _center_with_convention_data(center.id)
            # MD-2 : center_id est une FK non nullable — le centre existe.
            assert full_center is not None
            signed_pdf = _render_convention_pdf(
                full_center,
                signature={
                    "data_uri": _data_uri(sig_png),
                    "name": submitter_name,
                    "date_fr": date_fr,
                },
            )
        else:
            # §4 tampon : autres PDF → image + attribution en bas de la
            # dernière page, sans chevaucher le texte.
            signed_pdf = stamp_last_page(
                _document_bytes(doc),
                sig_png,
                [attribution, f"Demande de signature n° {req.id}"],
            )
    except SignatureStampError as exc:
        return _render_sign_page(req, center, token, error=str(exc))
    except Exception:
        logger.exception("Failed to build signed PDF for signing request %s", req.id)
        return _render_sign_page(req, center, token, error="Échec de la génération du PDF signé.")

    # §5 — image de signature stockée comme Document (disque seul : fichier
    # auxiliaire, jamais sur Drive).
    sig_stored = f"{date.today().isoformat()}_signature_{secrets.token_hex(4)}.png"
    sig_dir = os.path.join(current_app.config["UPLOAD_FOLDER"], "documents")
    os.makedirs(sig_dir, exist_ok=True)
    with open(os.path.join(sig_dir, sig_stored), "wb") as fh:
        fh.write(sig_png)
    sig_doc = Document(
        original_filename="signature.png",
        stored_filename=sig_stored,
        type=DocumentType.OTHER.value,
        category="signature_image",
        mime_type="image/png",
        size_bytes=len(sig_png),
        description=f"Image de signature — demande n° {req.id}",
    )
    db.session.add(sig_doc)
    db.session.flush()

    slug = re.sub(r"[^a-z0-9]+", "-", center.name.lower()).strip("-")[:40] or "convention"
    stored_name = f"{date.today().isoformat()}_contract_signe_{slug}-{secrets.token_hex(4)}.pdf"
    signed_doc = _store_signed_document(
        center,
        stored_name,
        f"convention_signee_{slug}.pdf",
        signed_pdf,
        f"Convention signée (électronique) — {center.name}",
    )

    req.signature_document_id = sig_doc.id
    req.signature_method = method
    req.sign_ip = request.remote_addr
    req.consent_version = _CONSENT_VERSION
    req.signed_document_id = signed_doc.id
    req.status = SigningStatus.COMPLETED
    req.submitted_at = datetime.now(UTC)
    req.submitter_name = submitter_name
    req.notes = notes
    db.session.commit()

    portal_url = url_for("centers.detail", center_id=center.id, _external=True)
    _notify_bureau_signing_completed(center, submitter_name, portal_url)
    return redirect(url_for("centers.sign_document", token=token))


@bp.route("/sign/<token>", methods=["GET", "POST"])
@limiter.limit("10 per hour", key_func=token_route_limiter_key)
def sign_document(token: str):
    """Public page: read the document, sign electronically or return a scan."""
    req = db.session.scalars(db.select(SigningRequest).where(SigningRequest.token == token)).first()
    if req is None or req.status == SigningStatus.CANCELLED:
        abort(403)

    center = db.session.get(Center, req.center_id)
    if center is None:
        abort(404)

    if request.method == "POST":
        if req.status == SigningStatus.COMPLETED:
            # Double POST : la page token elle-même affiche l'état « déjà signé ».
            return redirect(url_for("centers.sign_document", token=token))
        file = request.files.get("signed_file")
        if file is not None and file.filename:
            return _complete_signing_with_scan(req, center, token)
        return _complete_signing_electronically(req, center, token)

    return _render_sign_page(req, center, token)


@bp.route("/sign/<token>/document")
@limiter.limit("30 per hour", key_func=token_route_limiter_key)
def sign_document_download(token: str):
    """Public download of the document to sign, authorised by the signing token."""
    from flask import send_file

    req = db.session.scalars(db.select(SigningRequest).where(SigningRequest.token == token)).first()
    if req is None or req.status == SigningStatus.CANCELLED or req.document is None:
        abort(404)

    doc = req.document

    if doc.drive_file_id:
        try:
            from app.services.drive import DriveService

            data = DriveService.from_db().download_file(doc.drive_file_id)
            # Content-Type is derived from the server-stored filename, never
            # from doc.mime_type (legacy rows may hold the client claim).
            return Response(
                data,
                mimetype=mimetypes.guess_type(doc.stored_filename)[0] or "application/octet-stream",
                headers={
                    "Content-Disposition": f'attachment; filename="{doc.original_filename}"',
                    "Cache-Control": "private, no-store",
                },
            )
        except Exception:
            logger.exception("Drive proxy failed for signing token %s", token)
            abort(502)

    file_path = os.path.join(current_app.config["UPLOAD_FOLDER"], doc.subdir, doc.stored_filename)
    real_path = os.path.realpath(file_path)
    upload_folder = os.path.realpath(current_app.config["UPLOAD_FOLDER"])
    if not real_path.startswith(upload_folder + os.sep):
        abort(403)
    if not os.path.isfile(file_path):
        abort(404)

    return send_file(file_path, download_name=doc.original_filename, as_attachment=True)


@bp.route("/sign/<token>/document/inline")
@limiter.limit("30 per hour", key_func=token_route_limiter_key)
def sign_document_inline(token: str):
    """Sert le document à signer en inline (viewer intégré, spec §1)."""
    req = db.session.scalars(db.select(SigningRequest).where(SigningRequest.token == token)).first()
    if req is None or req.status == SigningStatus.CANCELLED or req.document is None:
        abort(404)
    return _serve_token_document(req.document, inline=True)


@bp.route("/sign/<token>/signed.pdf")
@limiter.limit("30 per hour", key_func=token_route_limiter_key)
def sign_document_signed_pdf(token: str):
    """Télécharge le PDF signé (électronique ou scan), autorisé par le token (spec §6)."""
    req = db.session.scalars(db.select(SigningRequest).where(SigningRequest.token == token)).first()
    if req is None or req.status == SigningStatus.CANCELLED or req.signed_document is None:
        abort(404)
    return _serve_token_document(req.signed_document, inline=False)


@bp.route("/sign/merci")
def sign_thanks():
    """Thank-you page after submitting a signed document."""
    return render_template("centers/sign_thanks.html")


def _notify_bureau_signing_completed(
    center: "Center", submitter_name: str, portal_url: str
) -> None:
    """Email all bureau members when a signed document is returned (best-effort)."""
    from app.models.user import User, UserRole
    from app.services.mailer import send_signing_completed_email

    bureau_users = db.session.scalars(db.select(User).where(User.role == UserRole.BUREAU)).all()
    for bu in bureau_users:
        if not bu.email:
            continue
        try:
            send_signing_completed_email(
                to_email=bu.email,
                full_name=bu.full_name,
                center_name=center.name,
                submitter_name=submitter_name,
                portal_url=portal_url,
            )
        except Exception:
            logger.exception("Failed to send signing completed alert to %s", bu.email)


# ---------------------------------------------------------------------------
# Global guestbook — members read-only, bureau moderates
# ---------------------------------------------------------------------------


@bp.route("/guestbook")
@permission_required(UserPermission.CENTERS)
def global_guestbook():
    """Show guestbook entries across all centers, with moderation for bureau.

    Uses an outer join so that center-less entries (left via a machine QR during
    an event) are included too.
    """
    stmt = (
        db.select(CenterFeedback)
        .outerjoin(CenterFeedback.center)
        .where(CenterFeedback.deleted_at.is_(None))
    )

    if not current_user.is_bureau:
        stmt = stmt.where(CenterFeedback.is_published.is_(True))

    feedbacks = db.session.scalars(stmt.order_by(CenterFeedback.submitted_at.desc())).all()

    return render_template("centers/global_guestbook.html", feedbacks=feedbacks)


@bp.route("/feedbacks/<int:fb_id>/publish", methods=["POST"])
@bureau_required
def publish_feedback_global(fb_id: int):
    """Publish a feedback entry by id (works for center-less event entries too)."""
    fb = db.session.get(CenterFeedback, fb_id)
    if fb is None:
        abort(404)
    fb.is_published = True
    fb.published_by_id = current_user.id
    fb.published_at = datetime.now(UTC)
    db.session.commit()
    flash("Témoignage publié.", "success")
    return redirect(request.referrer or url_for("centers.global_guestbook"))


@bp.route("/feedbacks/<int:fb_id>/unpublish", methods=["POST"])
@bureau_required
def unpublish_feedback_global(fb_id: int):
    """Unpublish a feedback entry by id (works for center-less event entries too)."""
    fb = db.session.get(CenterFeedback, fb_id)
    if fb is None:
        abort(404)
    fb.is_published = False
    fb.published_by_id = None
    fb.published_at = None
    db.session.commit()
    flash("Témoignage retiré de la publication.", "success")
    return redirect(request.referrer or url_for("centers.global_guestbook"))


@bp.route("/feedbacks/<int:fb_id>/delete", methods=["POST"])
@bureau_required
def delete_feedback(fb_id: int):
    """Move a feedback entry to the trash (soft delete — restored or purged)."""
    fb = db.session.get(CenterFeedback, fb_id)
    if fb is None or fb.deleted_at is not None:
        abort(404)
    fb.deleted_at = datetime.now(UTC)
    fb.deleted_by_id = current_user.id
    db.session.commit()
    # Navbar effect flag (spec 2026-12-20-corbeille-contenu R2) — no visible
    # success flash (MD-6).
    session["trash_bump"] = fb.submitted_by
    return redirect(request.referrer or url_for("centers.global_guestbook"))
