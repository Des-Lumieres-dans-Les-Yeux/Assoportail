"""Members blueprint routes — member management and member profile."""

from datetime import UTC, date, datetime, timedelta
from typing import cast

from flask import Response, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.orm import selectinload

from app.blueprints.members import bp
from app.blueprints.members.forms import (
    ApiTokenCreateForm,
    ApiTokenRevokeForm,
    CashMembershipForm,
    DeleteMemberForm,
    HelloAssoMembershipForm,
    HelloAssoSettingsForm,
    MemberCreateForm,
    MemberEditForm,
    ProfileEditForm,
)
from app.decorators import bureau_required
from app.extensions import db
from app.models.api_token import ApiToken
from app.models.helloasso import (
    HelloAssoPendingItem,
    HelloAssoPendingStatus,
    HelloAssoSettings,
    HelloAssoSyncState,
)
from app.models.member import Membership, MembershipSource
from app.models.task import Task, TaskStatus
from app.models.user import (
    USER_ROLE_LABELS,
    User,
    UserGender,
    UserRole,
)
from app.services.csv_io import export_members_csv, parse_members_csv
from app.services.helloasso import MEMBERSHIP_DURATION_DAYS, suggested_role_for_item_name

# ---------------------------------------------------------------------------
# Member list and detail — bureau only
# ---------------------------------------------------------------------------


def _member_volunteer_hours() -> dict[int, float]:
    """Compute total volunteer hours per member (user_id → hours).

    For each slot where a member declared present/maybe, counts the
    slot duration multiplied by their presence.
    """
    from app.models.event import Event, EventSlot, SlotAvailability

    rows = db.session.execute(
        db.select(
            SlotAvailability.user_id,
            EventSlot.start_time,
            EventSlot.end_time,
        )
        .join(EventSlot, SlotAvailability.slot_id == EventSlot.id)
        .join(Event, EventSlot.event_id == Event.id)
        .where(
            SlotAvailability.status.in_(["present", "maybe"]),
            Event.status == "completed",
        )
    ).all()

    hours: dict[int, float] = {}
    for user_id, start, end in rows:
        if start and end:
            duration_h = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) / 60
            if duration_h > 0:
                hours[user_id] = hours.get(user_id, 0.0) + duration_h
        else:
            # If no times are set, we don't add hours, but the event will still be
            # picked up by _member_event_participations for counting slots.
            pass

    # Time explicitly credited (task resolution, machine installs/moves).
    from app.models.volunteer_credit import VolunteerCredit

    credit_rows = db.session.execute(
        db.select(VolunteerCredit.user_id, db.func.sum(VolunteerCredit.hours)).group_by(
            VolunteerCredit.user_id
        )
    ).all()
    for user_id, total in credit_rows:
        hours[user_id] = hours.get(user_id, 0.0) + float(total)

    return hours


@bp.route("/")
@bureau_required
def list_members():
    """Render the full member list with current membership status."""
    query = (
        db.select(User)
        .options(selectinload(User.memberships))
        .order_by(User.last_name, User.first_name)
    )

    search = request.args.get("q", "").strip()
    if search:
        pattern = f"%{search}%"
        query = query.where(
            db.or_(
                User.first_name.ilike(pattern),
                User.last_name.ilike(pattern),
                User.email.ilike(pattern),
                User.phone.ilike(pattern),
            )
        )

    users = db.session.scalars(query).all()
    vol_hours = _member_volunteer_hours()

    members = []
    for user in users:
        latest = max(user.memberships, key=lambda m: m.created_at, default=None)
        members.append((user, latest, round(vol_hours.get(user.id, 0.0), 1)))

    return render_template("members/list.html", members=members)


# ---------------------------------------------------------------------------
# Volunteers list — bureau only
# ---------------------------------------------------------------------------


@bp.route("/volunteers")
@bureau_required
def list_volunteers():
    """List external volunteers grouped by email, with total hours and events."""
    from sqlalchemy.orm import joinedload

    from app.models.event import (
        EventVolunteer,
        VolunteerSlotAvailability,
    )

    volunteers = (
        db.session.scalars(
            db.select(EventVolunteer)
            .options(
                joinedload(EventVolunteer.event),
                joinedload(EventVolunteer.slot_availabilities).joinedload(
                    VolunteerSlotAvailability.slot
                ),
            )
            .where(EventVolunteer.confirmed.is_(True))
            .order_by(EventVolunteer.name)
        )
        .unique()
        .all()
    )

    # Group by email
    grouped: dict[str, dict] = {}
    for vol in volunteers:
        email = vol.email.lower()
        if email not in grouped:
            grouped[email] = {
                "name": vol.name,
                "email": email,
                "events": [],
                "hours": 0.0,
                "volunteer_ids": [],
            }
        entry = grouped[email]
        entry["volunteer_ids"].append(vol.id)
        entry["events"].append(vol.event)

        # Compute hours from slot availabilities
        for va in vol.slot_availabilities:
            if va.status.value not in ("present", "maybe"):
                continue
            slot = va.slot
            if not slot.start_time or not slot.end_time:
                continue
            duration_h = (
                (slot.end_time.hour * 60 + slot.end_time.minute)
                - (slot.start_time.hour * 60 + slot.start_time.minute)
            ) / 60
            if duration_h > 0:
                entry["hours"] += duration_h

    # Round hours and sort by name
    for entry in grouped.values():
        entry["hours"] = round(entry["hours"], 1)

    volunteer_list = sorted(grouped.values(), key=lambda v: v["name"].lower())
    return render_template("members/volunteers.html", volunteers=volunteer_list)


@bp.route("/volunteers/<path:email>")
@bureau_required
def volunteer_detail(email: str):
    """Detail page for a volunteer grouped by email."""
    from sqlalchemy.orm import joinedload

    from app.models.event import EventVolunteer, VolunteerSlotAvailability

    volunteers = (
        db.session.scalars(
            db.select(EventVolunteer)
            .options(
                joinedload(EventVolunteer.event),
                joinedload(EventVolunteer.slot_availabilities).joinedload(
                    VolunteerSlotAvailability.slot
                ),
            )
            .where(
                db.func.lower(EventVolunteer.email) == email.lower(),
                EventVolunteer.confirmed.is_(True),
            )
            .order_by(EventVolunteer.registered_at.desc())
        )
        .unique()
        .all()
    )

    if not volunteers:
        abort(404)

    name = volunteers[0].name
    events_data = []
    total_hours = 0.0

    for vol in volunteers:
        hours = 0.0
        for va in vol.slot_availabilities:
            if va.status.value not in ("present", "maybe"):
                continue
            slot = va.slot
            if not slot.start_time or not slot.end_time:
                continue
            duration_h = (
                (slot.end_time.hour * 60 + slot.end_time.minute)
                - (slot.start_time.hour * 60 + slot.start_time.minute)
            ) / 60
            if duration_h > 0:
                hours += duration_h
        hours = round(hours, 1)
        total_hours += hours
        events_data.append(
            {
                "event": vol.event,
                "hours": hours,
                "registered_at": vol.registered_at,
            }
        )

    total_hours = round(total_hours, 1)
    return render_template(
        "members/volunteer_detail.html",
        name=name,
        email=email,
        events=events_data,
        total_hours=total_hours,
    )


@bp.route("/volunteers/<path:email>/certificate.pdf")
@bureau_required
def volunteer_certificate(email: str):
    """Generate a volunteer certificate PDF for an external volunteer."""
    import base64
    from datetime import date

    from sqlalchemy.orm import joinedload

    from app.models.config import AssociationConfig
    from app.models.event import EventVolunteer, VolunteerSlotAvailability

    volunteers = (
        db.session.scalars(
            db.select(EventVolunteer)
            .options(
                joinedload(EventVolunteer.event),
                joinedload(EventVolunteer.slot_availabilities).joinedload(
                    VolunteerSlotAvailability.slot
                ),
            )
            .where(
                db.func.lower(EventVolunteer.email) == email.lower(),
                EventVolunteer.confirmed.is_(True),
            )
            .order_by(EventVolunteer.registered_at.desc())
        )
        .unique()
        .all()
    )

    if not volunteers:
        abort(404)

    name = volunteers[0].name
    participations = []
    total_hours = 0.0

    for vol in volunteers:
        hours = 0.0
        for va in vol.slot_availabilities:
            if va.status.value not in ("present", "maybe"):
                continue
            slot = va.slot
            if not slot.start_time or not slot.end_time:
                continue
            duration_h = (
                (slot.end_time.hour * 60 + slot.end_time.minute)
                - (slot.start_time.hour * 60 + slot.start_time.minute)
            ) / 60
            if duration_h > 0:
                hours += duration_h
        hours = round(hours, 1)
        total_hours += hours
        participations.append(
            {
                "title": vol.event.title,
                "event_date": vol.event.event_date,
                "location": vol.event.location,
                "hours": hours,
            }
        )

    total_hours = round(total_hours, 1)
    if total_hours <= 0:
        flash("Aucune heure de bénévolat enregistrée pour ce bénévole.", "warning")
        return redirect(url_for("members.volunteer_detail", email=email))

    cfg = AssociationConfig.get()
    logo_data = base64.b64encode(cfg.logo).decode("ascii") if cfg.logo else None

    html = render_template(
        "members/certificate.html",
        config=cfg,
        logo_data=logo_data,
        volunteer_name=name,
        participations=participations,
        total_hours=total_hours,
        today=date.today(),
    )

    try:
        from weasyprint import HTML as WP

        pdf = WP(string=html, base_url=".").write_pdf()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("WeasyPrint PDF generation failed")
        return Response(html, mimetype="text/html")

    safe_name = name.replace(" ", "_")
    filename = f"certificat_benevolat_{safe_name}.pdf"
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# CSV export / import — bureau only
# ---------------------------------------------------------------------------


@bp.route("/export.csv")
@bureau_required
def export_csv():
    """Export all members as a CSV file."""
    users = db.session.scalars(db.select(User).order_by(User.last_name, User.first_name)).all()
    csv_data = export_members_csv(users)
    return Response(
        csv_data,
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=membres.csv"},
    )


@bp.route("/import", methods=["POST"])
@bureau_required
def import_csv():
    """Import members from an uploaded CSV file."""
    import secrets

    file = request.files.get("csv_file")
    if not file or not file.filename:
        flash("Aucun fichier sélectionné.", "warning")
        return redirect(url_for("members.list_members"))

    from werkzeug.utils import secure_filename as _secure

    if not _secure(file.filename).lower().endswith(".csv"):
        flash("Seuls les fichiers CSV sont acceptés.", "danger")
        return redirect(url_for("members.list_members"))

    rows, errors = parse_members_csv(file.read())

    if errors:
        for e in errors:
            flash(e, "danger")
        if not rows:
            return redirect(url_for("members.list_members"))

    # Single pre-load of existing emails — avoids the per-row existence query.
    existing_emails = set(
        db.session.scalars(
            db.select(User.email).where(User.email.in_([row["email"] for row in rows]))
        ).all()
    )

    pending: list[User] = []
    for row in rows:
        if row["email"] in existing_emails:
            flash(f"« {row['email']} » ignoré (existe déjà).", "warning")
            continue

        user = User(
            first_name=row["first_name"],
            last_name=row["last_name"],
            email=row["email"],
            phone=row["phone"],
            address=row["address"],
            gender=row["gender"],
            role=UserRole(row["role"]),
            is_active=True,
            must_change_password=True,
        )
        pending.append(user)
        existing_emails.add(row["email"])

    # MD-1: no temporary password — each member picks their own via a
    # single-use activation link; unusable random hash for now.
    # Hash passwords on a thread pool: User.set_password is pure (no session access).
    if pending:
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(lambda u: u.set_password(secrets.token_urlsafe(32)), pending))

    for user in pending:
        db.session.add(user)
    db.session.commit()
    from app.services.activation import queue_activation_email

    created = len(pending)
    # Revue 2026-12-06, point 1 : mise en file uniquement après le commit
    # réussi ; si un e-mail d'activation ne peut pas partir, le compte serait
    # inutilisable (mot de passe aléatoire inconnu, aucun lien) — on annule
    # sa création.
    failed = [user for user in pending if not queue_activation_email(user)]
    if failed:
        for user in failed:
            db.session.delete(user)
        db.session.commit()
        # Revue 2026-12-06, second passage, correction 3 : le message nomme
        # les membres concernés (file de tâches indisponible en plus de
        # l'adresse du portail non configurée).
        names = ", ".join(u.full_name for u in failed)
        flash(
            f"Impossible d'envoyer les e-mails d'activation à {names} "
            "(adresse du portail non configurée ou file de tâches indisponible) : "
            "les comptes concernés n'ont pas été créés.",
            "danger",
        )
    elif created:
        flash(
            f"{created} membre(s) importé(s). Un email d'activation a été envoyé à chacun.",
            "success",
        )
    return redirect(url_for("members.list_members"))


def _member_event_participations(user_id: int) -> list[dict]:
    """Return event participation details for a member.

    Each dict: {event, slots_count, hours}.
    """
    from app.models.event import Event, EventSlot, SlotAvailability

    rows = db.session.execute(
        db.select(
            Event.id,
            Event.title,
            Event.event_date,
            Event.location,
            EventSlot.start_time,
            EventSlot.end_time,
        )
        .join(EventSlot, EventSlot.event_id == Event.id)
        .join(SlotAvailability, SlotAvailability.slot_id == EventSlot.id)
        .where(
            SlotAvailability.user_id == user_id,
            SlotAvailability.status.in_(["present", "maybe"]),
            Event.status == "completed",
        )
        .order_by(Event.event_date.desc())
    ).all()

    events: dict[int, dict] = {}
    for eid, title, event_date, location, start, end in rows:
        if eid not in events:
            events[eid] = {
                "id": eid,
                "title": title,
                "event_date": event_date,
                "location": location,
                "slots": 0,
                "hours": 0.0,
            }
        events[eid]["slots"] += 1
        if start and end:
            duration_h = ((end.hour * 60 + end.minute) - (start.hour * 60 + start.minute)) / 60
            if duration_h > 0:
                events[eid]["hours"] += duration_h

    for e in events.values():
        e["hours"] = round(e["hours"], 1)
    return list(events.values())


@bp.route("/<int:user_id>")
@bureau_required
def detail(user_id: int):
    """Render the detail page for a single member."""
    from app.models.event import Expense

    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    memberships = db.session.scalars(
        db.select(Membership)
        .where(Membership.user_id == user_id)
        .order_by(Membership.created_at.desc())
    ).all()

    open_assigned_tasks = db.session.scalars(
        db.select(Task).where(
            Task.assigned_to_id == user_id,
            Task.status.in_([TaskStatus.OPEN, TaskStatus.IN_PROGRESS]),
        )
    ).all()

    other_members = db.session.scalars(
        db.select(User)
        .where(User.is_active.is_(True), User.id != user_id)
        .order_by(User.last_name, User.first_name)
    ).all()

    # Event participations and volunteer hours
    participations = _member_event_participations(user_id)
    total_hours = round(sum(p["hours"] for p in participations), 1)

    # Expenses
    expenses = db.session.scalars(
        db.select(Expense)
        .options(selectinload(Expense.event))
        .where(Expense.user_id == user_id)
        .order_by(Expense.submitted_at.desc())
    ).all()

    return render_template(
        "members/detail.html",
        member=user,
        memberships=memberships,
        membership_form=CashMembershipForm(),
        helloasso_form=HelloAssoMembershipForm(),
        delete_form=DeleteMemberForm(),
        open_assigned_tasks=open_assigned_tasks,
        other_members=other_members,
        participations=participations,
        total_hours=total_hours,
        expenses=expenses,
    )


# ---------------------------------------------------------------------------
# Create member — bureau only
# ---------------------------------------------------------------------------


@bp.route("/new", methods=["GET", "POST"])
@bureau_required
def create():
    """Create a new member account."""
    form = MemberCreateForm()

    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        existing = db.session.execute(db.select(User).filter_by(email=email)).scalar_one_or_none()
        if existing:
            # MD-1 : errors est une list au runtime après validate() (wtforms
            # core.py:215) ; les stubs élargissent vers tuple[()].
            cast("list[str]", form.email.errors).append("Cette adresse email est déjà utilisée.")
        else:
            # Les droits viennent du rôle (page « Droits par rôle »).
            role = UserRole(form.role.data)
            user = User(
                email=email,
                first_name=form.first_name.data.strip(),
                last_name=form.last_name.data.strip(),
                role=role,
                gender=form.gender.data,
                phone=(form.phone.data or "").strip() or None,
                address=(form.address.data or "").strip() or None,
                is_active=True,
                must_change_password=True,
            )
            # MD-1: the bureau sets no password — unusable random hash until
            # the member chooses one via the activation link.
            import secrets

            user.set_password(secrets.token_urlsafe(32))
            db.session.add(user)
            db.session.commit()
            from app.services.activation import queue_activation_email

            if not queue_activation_email(user):
                # Without an activation email the account would be unusable:
                # it is removed.
                db.session.delete(user)
                db.session.commit()
                flash(
                    "Impossible d'envoyer l'e-mail d'activation (adresse du portail "
                    "non configurée ou file de tâches indisponible) : le membre "
                    "n'a pas été créé.",
                    "danger",
                )
            else:
                flash(
                    f"Membre {user.full_name} créé. Un email avec un lien "
                    "d'activation a été envoyé.",
                    "success",
                )
                return redirect(url_for("members.detail", user_id=user.id))

    return render_template(
        "members/form.html",
        form=form,
        title="Nouveau membre",
    )


# ---------------------------------------------------------------------------
# Edit member — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:user_id>/edit", methods=["GET", "POST"])
@bureau_required
def edit(user_id: int):
    """Edit an existing member's profile."""
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    form = MemberEditForm(obj=user)

    if form.validate_on_submit():
        new_email = form.email.data.strip().lower()
        if new_email != user.email:
            conflict = db.session.execute(
                db.select(User).filter_by(email=new_email)
            ).scalar_one_or_none()
            if conflict:
                # MD-1 : errors est une list au runtime après validate() (wtforms).
                cast("list[str]", form.email.errors).append(
                    "Cette adresse email est déjà utilisée."
                )
                return render_template(
                    "members/form.html",
                    form=form,
                    title="Modifier le membre",
                    member=user,
                )

        user.first_name = form.first_name.data.strip()
        user.last_name = form.last_name.data.strip()
        user.email = new_email
        # MD-4(2) : SelectField choices fermés → data ∈ choices après
        # validate_on_submit (None échoue la validation — vérifié wtforms) ;
        # construction explicite des enums (StrEnum — écriture DB identique).
        assert form.role.data is not None
        assert form.gender.data is not None
        user.role = UserRole(form.role.data)
        user.gender = UserGender(form.gender.data)
        user.phone = (form.phone.data or "").strip() or None
        user.address = (form.address.data or "").strip() or None
        user.is_active = form.is_active.data
        db.session.commit()
        flash("Profil mis à jour.", "success")
        return redirect(url_for("members.detail", user_id=user.id))

    return render_template(
        "members/form.html",
        form=form,
        title="Modifier le membre",
        member=user,
    )


# ---------------------------------------------------------------------------
# Add cash membership — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:user_id>/membership/new", methods=["POST"])
@bureau_required
def add_membership(user_id: int):
    """Record a cash membership payment for a member."""
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    form = CashMembershipForm()
    if form.validate_on_submit():
        membership = Membership(
            user_id=user.id,
            source=MembershipSource.CASH,
            amount=form.amount.data,
            started_at=form.started_at.data,
            expires_at=form.expires_at.data,
            notes=(form.notes.data or "").strip() or None,
            is_pending=False,
        )
        db.session.add(membership)
        db.session.commit()
        flash("Cotisation enregistrée.", "success")
    else:
        for field_errors in form.errors.values():
            for error in field_errors:
                flash(error, "danger")

    return redirect(url_for("members.detail", user_id=user_id))


# ---------------------------------------------------------------------------
# Member certificate — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:user_id>/certificate.pdf")
@bureau_required
def member_certificate(user_id: int):
    """Generate a volunteer certificate PDF for a member."""
    import base64
    from datetime import date

    from app.models.config import AssociationConfig

    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    participations = _member_event_participations(user_id)
    total_hours = round(sum(p["hours"] for p in participations), 1)

    if total_hours <= 0:
        flash("Aucune heure de bénévolat enregistrée pour ce membre.", "warning")
        return redirect(url_for("members.detail", user_id=user_id))

    cfg = AssociationConfig.get()
    logo_data = base64.b64encode(cfg.logo).decode("ascii") if cfg.logo else None

    html = render_template(
        "members/certificate.html",
        config=cfg,
        logo_data=logo_data,
        volunteer_name=user.full_name,
        participations=participations,
        total_hours=total_hours,
        today=date.today(),
    )

    try:
        from weasyprint import HTML as WP

        pdf = WP(string=html, base_url=".").write_pdf()
    except Exception:
        import logging

        logging.getLogger(__name__).exception("WeasyPrint PDF generation failed")
        return Response(html, mimetype="text/html")

    filename = f"certificat_benevolat_{user.last_name}_{user.first_name}.pdf"
    return Response(
        pdf,
        mimetype="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


# ---------------------------------------------------------------------------
# Add HelloAsso membership — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:user_id>/membership/helloasso", methods=["POST"])
@bureau_required
def add_helloasso_membership(user_id: int):
    """Declare a HelloAsso membership (payment handled externally)."""
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    form = HelloAssoMembershipForm()
    if form.validate_on_submit():
        membership = Membership(
            user_id=user.id,
            source=MembershipSource.HELLOASSO,
            amount=0,
            started_at=form.started_at.data,
            expires_at=form.expires_at.data,
            notes=(form.notes.data or "").strip() or None,
            is_pending=False,
        )
        db.session.add(membership)
        db.session.commit()
        flash("Adhésion HelloAsso enregistrée.", "success")
    else:
        for field_errors in form.errors.values():
            for error in field_errors:
                flash(error, "danger")

    return redirect(url_for("members.detail", user_id=user_id))


# ---------------------------------------------------------------------------
# HelloAsso soutiens, qualification & portal settings — bureau only
# (spec P2b-2 ; section soutiens remplacée par spec 2026-12-10-rbac-soutiens R4)
# ---------------------------------------------------------------------------


@bp.route("/droits", methods=["GET", "POST"])
@bureau_required
def role_permissions():
    """Droits par rôle : catégories accessibles aux membres actifs et soutiens.

    Le bureau a toujours tout (colonne affichée, non modifiable). Les
    catégories dont toutes les pages sont réservées au bureau (membres,
    trésorerie, mailing) ne sont pas réglables.
    """
    from app.blueprints.members.forms import RolePermissionsForm
    from app.models.role_permission import (
        BUREAU_ONLY_PERMISSIONS,
        CONFIGURABLE_ROLES,
        EDITABLE_PERMISSIONS,
        PERMISSION_LABELS,
        RolePermission,
        permissions_for_role,
        save_role_permissions,
    )

    form = RolePermissionsForm()
    if form.validate_on_submit():
        matrix = {
            role.value: {
                perm
                for perm in EDITABLE_PERMISSIONS
                if request.form.get(f"perm-{role.value}-{perm}") == "on"
            }
            for role in CONFIGURABLE_ROLES
        }
        save_role_permissions(matrix, updated_by_id=current_user.id)
        db.session.commit()
        flash("Droits par rôle enregistrés.", "success")
        return redirect(url_for("members.role_permissions"))

    rows = db.session.scalars(db.select(RolePermission)).all()
    last_update = max(rows, key=lambda r: r.updated_at, default=None)
    role_counts = dict(
        db.session.execute(
            db.select(User.role, db.func.count(User.id))
            .where(User.is_active.is_(True))
            .group_by(User.role)
        ).all()
    )
    return render_template(
        "members/role_permissions.html",
        form=form,
        roles=CONFIGURABLE_ROLES,
        role_labels=USER_ROLE_LABELS,
        role_counts=role_counts,
        editable=EDITABLE_PERMISSIONS,
        bureau_only=[p for p in PERMISSION_LABELS if p in BUREAU_ONLY_PERMISSIONS],
        labels=PERMISSION_LABELS,
        granted={role.value: permissions_for_role(role) for role in CONFIGURABLE_ROLES},
        last_update=last_update,
    )


@bp.route("/soutiens")
@bureau_required
def list_soutiens():
    """Liste des USERS à rôle « soutien » et de leur dernière adhésion.

    RBAC 2026-12-10 R4 (choix 4a) : le soutien a un compte portail à accès
    restreint — plus de table « soutien sans compte ». Ordre desc par
    création du compte (spec R4).
    """
    soutiens = db.session.scalars(
        db.select(User).where(User.role == UserRole.SOUTIEN).order_by(User.created_at.desc())
    ).all()
    # Dernière adhésion par soutien (la plus récente d'abord → première vue).
    latest_membership: dict[int, Membership] = {}
    if soutiens:
        rows = db.session.scalars(
            db.select(Membership)
            .where(Membership.user_id.in_([u.id for u in soutiens]))
            .order_by(Membership.created_at.desc())
        ).all()
        for membership in rows:
            latest_membership.setdefault(membership.user_id, membership)
    sync_state = db.session.get(HelloAssoSyncState, 1)
    return render_template(
        "members/soutiens.html",
        soutiens=soutiens,
        latest_membership=latest_membership,
        last_order_date=sync_state.last_order_date if sync_state is not None else None,
        today=date.today(),
    )


@bp.route("/helloasso/qualification")
@bureau_required
def helloasso_qualification():
    """Panel « Qualification HelloAsso » (spec 2026-12-10-rbac-soutiens R7).

    Liste les items non importés (``helloasso_pending_items``, statut
    pending) ; ``?qualify=<helloasso_item_id>`` ouvre le bloc de
    qualification avec le rôle suggéré (motifs « soutien » des réglages).
    """
    pending = db.session.scalars(
        db.select(HelloAssoPendingItem)
        .where(HelloAssoPendingItem.status == HelloAssoPendingStatus.PENDING)
        .order_by(HelloAssoPendingItem.created_at.desc())
    ).all()

    qualify_item = None
    qualify_id = request.args.get("qualify", type=int)
    if qualify_id is not None:
        qualify_item = db.session.execute(
            db.select(HelloAssoPendingItem).where(
                HelloAssoPendingItem.helloasso_item_id == qualify_id,
                HelloAssoPendingItem.status == HelloAssoPendingStatus.PENDING,
            )
        ).scalar_one_or_none()

    suggested_role: UserRole | None = None
    if qualify_item is not None:
        suggested_role = suggested_role_for_item_name(qualify_item.item_name)

    # Comptes proposés à l'assignation (mode « membre existant »).
    portal_users = db.session.scalars(
        db.select(User).order_by(User.last_name, User.first_name)
    ).all()

    return render_template(
        "members/helloasso_qualification.html",
        pending=pending,
        qualify_item=qualify_item,
        suggested_role=suggested_role,
        suggested_role_label=(
            USER_ROLE_LABELS[suggested_role] if suggested_role is not None else None
        ),
        portal_users=portal_users,
        role_choices=[(r.value, USER_ROLE_LABELS[r]) for r in UserRole],
        today=date.today(),
    )


@bp.route("/helloasso/qualification/<int:helloasso_item_id>/qualify", methods=["POST"])
@bureau_required
def qualify_pending_item(helloasso_item_id: int):
    """Qualifie un item pending : assignation à un compte existant ou
    création d'un nouveau membre (spec 2026-12-10-rbac-soutiens R7).

    L'adhésion montée reprend l'item (montant, dates commande + 365 j,
    ids HelloAsso) ; le rôle du compte existant n'est JAMAIS modifié.
    Item déjà traité (qualified/dismissed) → refus nommé, pas de doublon.
    """
    item = db.session.execute(
        db.select(HelloAssoPendingItem).where(
            HelloAssoPendingItem.helloasso_item_id == helloasso_item_id,
            HelloAssoPendingItem.status == HelloAssoPendingStatus.PENDING,
        )
    ).scalar_one_or_none()
    if item is None:
        flash("Item introuvable ou déjà traité.", "danger")
        return redirect(url_for("members.helloasso_qualification"))

    mode = request.form.get("mode")
    if mode == "existing":
        _qualify_existing(item)
    elif mode == "new":
        _qualify_new_member(item)
    else:
        flash("Mode de qualification inconnu.", "danger")
    return redirect(url_for("members.helloasso_qualification"))


def _mount_pending_membership(item: HelloAssoPendingItem, user_id: int) -> Membership:
    """Monte la Membership HelloAsso de l'item sur le compte choisi."""
    membership = Membership(
        user_id=user_id,
        source=MembershipSource.HELLOASSO,
        amount=item.amount,
        started_at=item.order_date,
        expires_at=item.order_date + timedelta(days=MEMBERSHIP_DURATION_DAYS),
        helloasso_order_id=item.helloasso_order_id,
        helloasso_item_id=item.helloasso_item_id,
        is_pending=False,
    )
    db.session.add(membership)
    return membership


def _qualify_existing(item: HelloAssoPendingItem) -> None:
    """Assignation à un membre existant — son rôle n'est pas modifié."""
    user_id = request.form.get("existing_user_id", type=int)
    user = db.session.get(User, user_id) if user_id is not None else None
    if user is None:
        flash("Choisissez un membre du portail à qualifier.", "danger")
        return
    already = db.session.execute(
        db.select(Membership.id).filter_by(helloasso_item_id=item.helloasso_item_id)
    ).first()
    if already is not None:
        flash("Une adhésion existe déjà pour cet item HelloAsso.", "danger")
        return
    _mount_pending_membership(item, user.id)
    item.status = HelloAssoPendingStatus.QUALIFIED
    db.session.commit()
    flash(f"Adhésion rattachée au compte {user.full_name}.", "success")


def _qualify_new_member(item: HelloAssoPendingItem) -> None:
    """Création d'un nouveau membre depuis l'item pending.

    « Activer le compte immédiatement » coché → flux d'activation existant
    (``queue_activation_email``) ; échec de la file → AUCUN compte créé
    (même garde que ``members.create``). Décoché → compte en attente,
    mot de passe aléatoire inutilisable, aucun email.
    Les droits viennent du rôle (page « Droits par rôle »).
    """
    import secrets

    first = (request.form.get("new_first_name") or "").strip()
    last = (request.form.get("new_last_name") or "").strip()
    email = (request.form.get("new_email") or "").strip().lower()
    role_value = request.form.get("new_role") or UserRole.MEMBER.value
    is_active = bool(request.form.get("new_is_active"))

    if not first or not last or not email:
        flash("Prénom, nom et email du nouveau membre sont obligatoires.", "danger")
        return
    valid_roles = {r.value for r in UserRole}
    if role_value not in valid_roles:
        flash("Rôle invalide.", "danger")
        return
    existing = db.session.execute(db.select(User).filter_by(email=email)).scalar_one_or_none()
    if existing is not None:
        flash("Cette adresse email est déjà utilisée.", "danger")
        return

    role = UserRole(role_value)
    user = User(
        email=email,
        first_name=first,
        last_name=last,
        role=role,
        is_active=is_active,
        must_change_password=True,
    )
    user.set_password(secrets.token_urlsafe(32))
    if is_active:
        from app.services.activation import queue_activation_email

        if not queue_activation_email(user):
            flash(
                "Impossible d'envoyer l'e-mail d'activation (adresse du portail "
                "non configurée ou file de tâches indisponible) : le compte "
                "n'a pas été créé.",
                "danger",
            )
            return
    db.session.add(user)
    db.session.flush()  # populate user.id before the FK insert
    _mount_pending_membership(item, user.id)
    item.status = HelloAssoPendingStatus.QUALIFIED
    db.session.commit()
    flash(f"Nouveau membre {user.full_name} créé et adhésion rattachée.", "success")


@bp.route("/helloasso/qualification/<int:helloasso_item_id>/dismiss", methods=["POST"])
@bureau_required
def dismiss_pending_item(helloasso_item_id: int):
    """Écarte un item pending (statut dismissed — la ligne est CONSERVÉE,
    piste d'audit, spec R7)."""
    item = db.session.execute(
        db.select(HelloAssoPendingItem).where(
            HelloAssoPendingItem.helloasso_item_id == helloasso_item_id,
            HelloAssoPendingItem.status == HelloAssoPendingStatus.PENDING,
        )
    ).scalar_one_or_none()
    if item is None:
        flash("Item introuvable ou déjà traité.", "danger")
        return redirect(url_for("members.helloasso_qualification"))
    item.status = HelloAssoPendingStatus.DISMISSED
    db.session.commit()
    flash("Item écarté (conservé pour la piste d'audit).", "success")
    return redirect(url_for("members.helloasso_qualification"))


@bp.route("/helloasso/parametres", methods=["GET", "POST"])
@bureau_required
def helloasso_settings():
    """Edit the HelloAsso business settings (bureau only — décision 2-a).

    Les credentials (client ID / secret) restent dans le ``.env`` du serveur :
    aucun champ credential ici (spec 2026-12-09-helloasso-p2b-soutiens §2 R3).
    """
    import json

    settings = HelloAssoSettings.get()
    sync_state = db.session.get(HelloAssoSyncState, 1)
    watermark = sync_state.last_order_date if sync_state is not None else None

    form = HelloAssoSettingsForm()
    if form.validate_on_submit():
        patterns = [
            line.strip()
            for line in (form.supporter_patterns.data or "").splitlines()
            if line.strip()
        ]
        settings.supporter_patterns = json.dumps(patterns, ensure_ascii=False)
        settings.sync_enabled = bool(form.sync_enabled.data)
        settings.start_date = form.start_date.data
        # Chaîne vide → NULL (spec P5 MD-2) : bouton profil et ligne email masqués.
        settings.renewal_url = (form.renewal_url.data or "").strip() or None
        settings.updated_at = datetime.now(UTC)
        db.session.commit()
        flash("Réglages HelloAsso enregistrés.", "success")
        return redirect(url_for("members.helloasso_settings"))

    if request.method == "POST":
        # POST invalide : erreurs en flash, rien n'est enregistré (pattern PRG).
        for field_errors in form.errors.values():
            for error in field_errors:
                flash(error, "danger")
        return redirect(url_for("members.helloasso_settings"))

    # GET : préremplissage depuis les réglages stockés.
    form.sync_enabled.data = settings.sync_enabled
    try:
        stored_patterns = json.loads(settings.supporter_patterns or "[]")
    except ValueError:
        stored_patterns = []
    form.supporter_patterns.data = (
        "\n".join(stored_patterns) if isinstance(stored_patterns, list) else ""
    )
    form.start_date.data = settings.start_date
    form.renewal_url.data = settings.renewal_url

    return render_template("members/helloasso_settings.html", form=form, watermark=watermark)


# ---------------------------------------------------------------------------
# Delete member — bureau only
# ---------------------------------------------------------------------------


@bp.route("/<int:user_id>/delete", methods=["POST"])
@bureau_required
def delete(user_id: int):
    """Delete a member account, optionally transferring their open tasks first."""
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    if user.id == current_user.id:
        flash("Vous ne pouvez pas supprimer votre propre compte.", "danger")
        return redirect(url_for("members.detail", user_id=user_id))

    form = DeleteMemberForm()
    if not form.validate_on_submit():
        abort(400)

    try:
        transfer_to_id = int(request.form.get("transfer_to_id", ""))
        if transfer_to_id <= 0:
            transfer_to_id = None
    except (ValueError, TypeError):
        transfer_to_id = None

    if transfer_to_id:
        transfer_to = db.session.get(User, transfer_to_id)
        if transfer_to and transfer_to.id != user_id and transfer_to.is_active:
            open_tasks = db.session.scalars(
                db.select(Task).where(
                    Task.assigned_to_id == user_id,
                    Task.status.in_([TaskStatus.OPEN, TaskStatus.IN_PROGRESS]),
                )
            ).all()
            for task in open_tasks:
                task.assigned_to_id = transfer_to_id
            db.session.flush()

    name = user.full_name
    db.session.delete(user)
    db.session.commit()
    flash(f"Le compte de {name} a été supprimé définitivement.", "success")
    return redirect(url_for("members.list_members"))


# ---------------------------------------------------------------------------
# Own profile — any authenticated member
# ---------------------------------------------------------------------------


@bp.route("/profile")
@login_required
def profile():
    """Render the currently authenticated user's own profile page."""
    memberships = db.session.scalars(
        db.select(Membership)
        .where(Membership.user_id == current_user.id)
        .order_by(Membership.created_at.desc())
    ).all()

    participations = _member_event_participations(current_user.id)
    total_hours = round(sum(p["hours"] for p in participations), 1)

    return render_template(
        "members/profile.html",
        member=current_user,
        memberships=memberships,
        participations=participations,
        total_hours=total_hours,
        # Spec P5 MD-3 : bouton « Renouveler mon adhésion » si l'URL est renseignée.
        renewal_url=HelloAssoSettings.get().renewal_url,
    )


@bp.route("/profile/edit", methods=["GET", "POST"])
@login_required
def edit_profile():
    """Allow the authenticated user to edit their own personal information."""
    form = ProfileEditForm(obj=current_user)

    if form.validate_on_submit():
        new_email = form.email.data.strip().lower()
        if new_email != current_user.email:
            conflict = db.session.execute(
                db.select(User).filter_by(email=new_email)
            ).scalar_one_or_none()
            if conflict:
                # MD-1 : errors est une list au runtime après validate() (wtforms).
                cast("list[str]", form.email.errors).append(
                    "Cette adresse email est déjà utilisée."
                )
                return render_template("members/profile_edit.html", form=form)

        current_user.first_name = form.first_name.data.strip()
        current_user.last_name = form.last_name.data.strip()
        current_user.email = new_email
        current_user.gender = form.gender.data
        current_user.phone = form.phone.data.strip() or None
        current_user.address = form.address.data.strip() or None
        db.session.commit()
        flash("Vos informations ont été mises à jour.", "success")
        return redirect(url_for("members.profile"))

    return render_template("members/profile_edit.html", form=form)


# ---------------------------------------------------------------------------
# RGPD purge — bureau only
# ---------------------------------------------------------------------------


@bp.route("/purge-inactive", methods=["GET", "POST"])
@bureau_required
def purge_inactive():
    """Show inactive accounts older than 2 years and allow bulk deletion (RGPD).

    Only accounts with ``is_active=False`` and last-updated more than 730 days ago
    are shown.  The bureau must confirm the purge by submitting the form.
    """
    from datetime import UTC, datetime, timedelta

    cutoff = datetime.now(UTC) - timedelta(days=730)
    candidates = db.session.scalars(
        db.select(User)
        .where(User.is_active.is_(False), User.updated_at < cutoff)
        .order_by(User.updated_at)
    ).all()

    if request.method == "POST":
        # CSRF is validated by Flask-WTF's global after-request hook
        count = len(candidates)
        for user in candidates:
            db.session.delete(user)
        db.session.commit()
        flash(
            f"{count} compte(s) inactif(s) supprimé(s) définitivement.",
            "success" if count else "info",
        )
        return redirect(url_for("members.list_members"))

    return render_template("members/purge_inactive.html", candidates=candidates, cutoff=cutoff)


# ---------------------------------------------------------------------------
# API token management — bureau only
# ---------------------------------------------------------------------------


@bp.route("/api-tokens")
@bureau_required
def api_tokens():
    """List all API tokens belonging to the current user."""
    tokens = (
        ApiToken.query.filter_by(user_id=current_user.id).order_by(ApiToken.created_at.desc()).all()
    )
    create_form = ApiTokenCreateForm()
    revoke_form = ApiTokenRevokeForm()
    return render_template(
        "members/api_tokens.html",
        tokens=tokens,
        create_form=create_form,
        revoke_form=revoke_form,
        new_token=None,
        now=datetime.now(UTC),
    )


@bp.route("/api-tokens", methods=["POST"])
@bureau_required
def create_api_token():
    """Generate a new API token for the current user."""
    form = ApiTokenCreateForm()
    if form.validate_on_submit():
        # coerce=lambda x: int(x) if x else None : expires_days est int | None à
        # l'exécution ; les stubs SelectField ignorent coerce et annoncent str.
        expires_days = cast("int | None", form.expires_days.data)
        expires_at = datetime.now(UTC) + timedelta(days=expires_days) if expires_days else None
        plaintext, token = ApiToken.generate(
            name=form.name.data,
            user_id=current_user.id,
            expires_at=expires_at,
        )
        db.session.add(token)
        db.session.commit()
        flash(
            f"Token « {form.name.data} » créé avec succès. "
            "Copiez-le maintenant, il ne sera plus affiché.",
            "success",
        )
        tokens = (
            ApiToken.query.filter_by(user_id=current_user.id)
            .order_by(ApiToken.created_at.desc())
            .all()
        )
        revoke_form = ApiTokenRevokeForm()
        return render_template(
            "members/api_tokens.html",
            tokens=tokens,
            create_form=ApiTokenCreateForm(),
            revoke_form=revoke_form,
            new_token=plaintext,
            now=datetime.now(UTC),
        )
    flash("Erreur dans le formulaire. Veuillez corriger les champs.", "danger")
    return redirect(url_for("members.api_tokens"))


@bp.route("/api-tokens/<int:token_id>/revoke", methods=["POST"])
@bureau_required
def revoke_api_token(token_id: int):
    """Revoke an API token owned by the current user."""
    form = ApiTokenRevokeForm()
    if not form.validate_on_submit():
        abort(400)
    token = db.session.get(ApiToken, token_id)
    if token is None:
        abort(404)
    if token.user_id != current_user.id:
        abort(403)
    token.revoked = True
    db.session.commit()
    flash("Token révoqué.", "success")
    return redirect(url_for("members.api_tokens"))
