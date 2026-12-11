"""Transactional email delivery.

Strategy
--------
1. If a Gmail OAuth2 token is stored in the database, send via the Gmail API
   (uses the association's own Gmail address as sender — no SMTP credentials
   needed and no risk of landing in spam).
2. If Gmail is unavailable or not configured, fall back to SMTP using the
   ``SMTP_*`` environment variables.

Errors are always logged but never raised to the caller — a failed welcome
email must not prevent the account from being created.
"""

from __future__ import annotations

import base64
import logging
import mimetypes
import smtplib
from datetime import date, datetime
from email import encoders
from email.mime.application import MIMEApplication
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

from flask import current_app

logger = logging.getLogger(__name__)


def _clean_header(value: str) -> str:
    """Strip CR/LF characters to prevent email header injection."""
    return value.replace("\r", "").replace("\n", "")


def mask_email(email: str) -> str:
    """Return a partially masked email address suitable for log output.

    Keeps only the first two characters of the local part and the full domain
    so that logs remain useful for debugging without exposing PII.
    Example: "jean.dupont@example.com" → "je***@example.com"
    """
    try:
        local, domain = email.split("@", 1)
        return local[:2] + "***@" + domain
    except ValueError:
        return "***"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def send_membership_expiry_email(
    to_email: str,
    full_name: str,
    expires_at: date,
    days_remaining: int,
    portal_url: str,
    renewal_url: str | None = None,
) -> None:
    """Remind a member that their membership is about to expire.

    Spec 2026-12-11-helloasso-p5 MD-4 : ``renewal_url`` renseigné → une ligne
    « Renouveler directement sur HelloAsso » est ajoutée après le paragraphe
    portail ; sinon le corps est strictement identique à l'existant.
    """
    subject = f"Votre adhésion expire dans {days_remaining} jour{'s' if days_remaining > 1 else ''}"
    helloasso_line = (
        f"Renouveler directement sur HelloAsso :\n{renewal_url}\n\n" if renewal_url else ""
    )
    body = (
        f"Bonjour {full_name},\n\n"
        f"Votre adhésion à l'association arrive à expiration "
        f"le {expires_at.strftime('%d/%m/%Y')} "
        f"(dans {days_remaining} jour{'s' if days_remaining > 1 else ''}).\n\n"
        f"Pour renouveler votre adhésion, rendez-vous sur le portail :\n{portal_url}\n\n"
        f"{helloasso_line}"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    _deliver(to_email, subject, body)


def send_event_reminder_email(
    to_email: str,
    full_name: str,
    event_title: str,
    event_date: datetime,
    event_location: str | None,
    portal_url: str,
) -> None:
    """Remind an attendee of an upcoming event (J-3)."""
    subject = f"Rappel — {event_title} dans 3 jours"
    location_line = f"  Lieu       : {event_location}\n" if event_location else ""
    body = (
        f"Bonjour {full_name},\n\n"
        f"Rappel : l'événement « {event_title} » auquel vous êtes inscrit(e) "
        f"a lieu dans 3 jours.\n\n"
        f"  Date       : {event_date.strftime('%d/%m/%Y à %H:%M')}\n"
        f"{location_line}"
        f"\nConsultez les détails : {portal_url}\n\n"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    _deliver(to_email, subject, body)


def send_task_assigned_email(
    to_email: str,
    full_name: str,
    task_title: str,
    task_description: str | None,
    assigner_name: str,
    portal_url: str,
) -> None:
    """Notify a member that a task has been assigned to them."""
    subject = f"Tâche assignée — {task_title}"
    desc_line = f"\nDescription : {task_description}\n" if task_description else ""
    body = (
        f"Bonjour {full_name},\n\n"
        f"{assigner_name} vous a assigné une tâche :\n\n"
        f"  Tâche       : {task_title}\n"
        f"{desc_line}"
        f"\nConsultez la tâche : {portal_url}\n\n"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    _deliver(to_email, subject, body)


def send_installation_request_email(
    to_email: str,
    full_name: str,
    center_name: str,
    contact_name: str,
    contact_email: str,
    city: str,
    portal_url: str,
) -> None:
    """Notify a bureau member of a new public installation request."""
    subject = f"Nouvelle demande d'installation — {center_name}"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Une nouvelle demande d'installation de flipper a été soumise"
        f" via le formulaire public.\n\n"
        f"  Établissement : {center_name}\n"
        f"  Ville         : {city}\n"
        f"  Contact       : {contact_name} ({contact_email})\n\n"
        f"Consultez et traitez la demande : {portal_url}\n\n"
        f"Cordialement,\n"
        f"Assoportail (notification automatique)"
    )
    _deliver(to_email, subject, body)


def send_new_member_pending_email(
    to_email: str,
    full_name: str,
    member_name: str,
    member_email: str,
    portal_url: str,
    suggested_role: str,
) -> None:
    """Notify a bureau member of a new pending member account to qualify.

    Spec 2026-12-09-helloasso-integration §5 P2 (MD-4) : une adhésion
    HelloAsso importée pour une personne inconnue du portail crée un compte
    EN ATTENTE — le bureau le qualifie (rôle, activation) via sa fiche.
    Spec 2026-12-10-rbac-soutiens R3 : le compte naît avec un rôle déjà
    déduit des motifs (« Membre actif » / « Membre soutien ») — le bureau
    valide ou corrige ; le rôle suggéré est indiqué dans l'email.
    """
    subject = f"Nouveau membre à qualifier — {member_name}"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Une adhésion HelloAsso a été importée pour « {member_name} » "
        f"({member_email}), personne jusqu'ici inconnue du portail.\n\n"
        f"Un compte en attente a été créé (rôle suggéré : {suggested_role}) — "
        f"le bureau doit le qualifier (rôle, activation) depuis sa fiche.\n\n"
        f"Consulter la fiche : {portal_url}\n\n"
        f"Cordialement,\n"
        f"Assoportail (notification automatique)"
    )
    _deliver(to_email, subject, body)


def send_breakdown_alert_email(
    to_email: str,
    full_name: str,
    center_name: str,
    description: str,
    reporter_name: str,
    portal_url: str,
) -> None:
    """Alert a bureau member of a new breakdown report."""
    subject = f"Panne signalée — {center_name}"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Une panne a été signalée au centre « {center_name} » par {reporter_name}.\n\n"
        f"Description :\n{description}\n\n"
        f"Consultez la tâche créée : {portal_url}\n\n"
        f"Cordialement,\n"
        f"Assoportail (notification automatique)"
    )
    _deliver(to_email, subject, body)


def send_signing_request_email(
    to_email: str,
    contact_name: str,
    center_name: str,
    document_name: str,
    signing_url: str,
) -> None:
    """Notify a center contact that a document is waiting for their signature."""
    subject = f"Document à signer — {center_name}"
    body = (
        f"Bonjour {contact_name},\n\n"
        f"Un document vous a été envoyé par l'association Des Lumières Dans Les Yeux "
        f"pour signature concernant le centre « {center_name} ».\n\n"
        f"  Document : {document_name}\n\n"
        f"Pour signer et retourner le document, cliquez sur le lien suivant :\n"
        f"{signing_url}\n\n"
        f"Ce lien vous permet de :\n"
        f"  1. Télécharger le document à signer\n"
        f"  2. Imprimer, signer, scanner (ou signer numériquement)\n"
        f"  3. Déposer le document signé directement via le lien\n\n"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    _deliver(to_email, subject, body)


def send_signing_completed_email(
    to_email: str,
    full_name: str,
    center_name: str,
    submitter_name: str,
    portal_url: str,
) -> None:
    """Notify a bureau member that a signed document has been returned."""
    subject = f"Document signé reçu — {center_name}"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Le document envoyé au centre « {center_name} » a été signé et retourné "
        f"par {submitter_name}.\n\n"
        f"Consultez le document signé sur la fiche du centre :\n{portal_url}\n\n"
        f"Cordialement,\n"
        f"Assoportail (notification automatique)"
    )
    _deliver(to_email, subject, body)


def send_center_documents_email(
    to_email: str,
    contact_name: str,
    center_name: str,
    doc_labels: list[str],
    attachments: list[tuple[str, bytes]],
) -> bool:
    """Send selected center documents (convention/guide/affiche) as attachments.

    Returns True/False reflecting actual delivery success, unlike ``_deliver``
    which never raises — the caller needs a truthful flash message.
    """
    asso_name = _association_name()
    if len(doc_labels) == 1:
        docs_line = doc_labels[0]
    else:
        docs_line = ", ".join(doc_labels[:-1]) + " et " + doc_labels[-1]
    subject = f"Documents du centre — {center_name}"
    body = (
        f"Bonjour {contact_name},\n\n"
        f"Veuillez trouver ci-joint, pour le centre « {center_name} » : {docs_line}.\n\n"
        f"Cordialement,\n"
        f"L'équipe {asso_name}"
    )
    return _deliver_with_attachments(to_email, subject, body, attachments)


def _association_name() -> str:
    from app.models.config import AssociationConfig

    return AssociationConfig.get().name or "l'association"


def send_cerfa_receipt_email(
    to_email: str,
    donor_name: str,
    amount: str,
    receipt_filename: str,
    docx_bytes: bytes,
) -> bool:
    """Send a filled CERFA receipt to a donor as an email attachment.

    Returns whether the message was actually delivered (Gmail API or SMTP).
    """
    asso_name = _association_name()
    subject = f"Votre reçu fiscal — {amount}"
    body = (
        f"Bonjour {donor_name},\n\n"
        f"Veuillez trouver ci-joint votre reçu fiscal pour votre don de {amount}.\n\n"
        f"Conservez ce document pour votre déclaration de revenus.\n\n"
        f"Cordialement,\n"
        f"L'équipe {asso_name}"
    )
    return _deliver_with_attachment(to_email, subject, body, receipt_filename, docx_bytes)


def compose_activation_email(
    to_email: str,
    full_name: str,
    activate_url: str,
) -> tuple[str, str]:
    """Compose the account-activation email (subject, body).

    The plaintext activation token appears only inside the link; the worker
    that mints the token composes and delivers the email.

    Args:
        to_email:     Recipient email address.
        full_name:    Recipient's full name.
        activate_url: Absolute URL of the password-choice page (single use, 24 h).
    """
    subject = "Activez votre compte Assoportail"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Un compte a été créé pour vous sur le portail Assoportail.\n\n"
        f"Choisissez votre mot de passe via le lien suivant "
        f"(valable 24 heures, à usage unique) :\n{activate_url}\n\n"
        f"Si vous n'êtes pas à l'origine de cette demande, ignorez ce message.\n\n"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    return subject, body


def send_password_reset_email(
    to_email: str,
    full_name: str,
    reset_url: str,
) -> None:
    """Send a password reset link.

    Args:
        to_email:  Recipient email address.
        full_name: Recipient's full name.
        reset_url: Absolute URL with the signed reset token.
    """
    subject = "Réinitialisation de votre mot de passe — Assoportail"
    body = (
        f"Bonjour {full_name},\n\n"
        f"Vous avez demandé la réinitialisation de votre mot de passe.\n\n"
        f"Cliquez sur le lien suivant (valide 30 minutes) :\n"
        f"{reset_url}\n\n"
        f"Si vous n'êtes pas à l'origine de cette demande, ignorez ce message.\n\n"
        f"Cordialement,\n"
        f"L'équipe Assoportail"
    )
    _deliver(to_email, subject, body)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _deliver(to_email: str, subject: str, body: str) -> None:
    """Try Gmail API; fall back to SMTP on any exception."""
    try:
        _send_via_gmail(to_email, subject, body)
        logger.info("Email sent via Gmail API to %s", mask_email(to_email))
    except Exception as gmail_exc:
        logger.info("Gmail unavailable (%s) — falling back to SMTP", gmail_exc)
        _send_via_smtp(to_email, subject, body)


def _deliver_with_attachment(
    to_email: str,
    subject: str,
    body: str,
    attachment_filename: str,
    attachment_bytes: bytes,
) -> bool:
    """Try Gmail API with attachment; fall back to SMTP on any exception.

    Returns whether the message was actually delivered.
    """
    return _deliver_with_attachments(
        to_email, subject, body, [(attachment_filename, attachment_bytes)]
    )


def _deliver_with_attachments(
    to_email: str,
    subject: str,
    body: str,
    attachments: list[tuple[str, bytes]],
) -> bool:
    """Try Gmail API with attachments; fall back to SMTP on any exception.

    Returns whether the message was actually delivered (via either channel).
    """
    try:
        _send_via_gmail_with_attachments(to_email, subject, body, attachments)
        logger.info("Email with attachment(s) sent via Gmail API to %s", mask_email(to_email))
        return True
    except Exception as gmail_exc:
        logger.info("Gmail unavailable (%s) — falling back to SMTP", gmail_exc)
        return _send_via_smtp_with_attachments(to_email, subject, body, attachments)


def _send_via_gmail(to_email: str, subject: str, body: str) -> None:
    """Send using the Gmail API (raises if no token or API error)."""
    from app.services.gmail import GmailClient

    msg = MIMEText(body, "plain", "utf-8")
    msg["To"] = _clean_header(to_email)
    msg["Subject"] = _clean_header(subject)
    # The From header is ignored by the Gmail API; it uses the authenticated account.

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    GmailClient.from_db().send_message(raw)


def _send_via_smtp(to_email: str, subject: str, body: str) -> None:
    """Send using SMTP (SMTP_* config keys)."""
    cfg = current_app.config
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = _clean_header(subject)
    msg["From"] = _clean_header(cfg["SMTP_FROM"])
    msg["To"] = _clean_header(to_email)

    try:
        with smtplib.SMTP(
            cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=cfg["SMTP_TIMEOUT"]
        ) as server:
            if cfg["SMTP_USE_TLS"]:
                server.starttls()
            if cfg["SMTP_USER"]:
                server.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
            server.send_message(msg)
        logger.info("Email sent via SMTP to %s", mask_email(to_email))
    except Exception:
        logger.exception("Failed to send email via SMTP to %s", mask_email(to_email))


def _attach_files(msg: MIMEMultipart, attachments: list[tuple[str, bytes]]) -> None:
    for filename, data in attachments:
        safe_filename = _clean_header(filename).replace('"', "'")
        # Real content type when guessable (PDF, DOCX, ...) — a blanket
        # application/octet-stream makes mail clients warn on open.
        mime_type = mimetypes.guess_type(safe_filename)[0]
        if mime_type and not mime_type.startswith("application/"):
            main_type, _, sub_type = mime_type.partition("/")
            # kwarg Name= : la signature stdlib est (maj, sous, *, policy, **params) ;
            # le dict positionnel levait TypeError (bug larvé T3, .txt et autres
            # non-application/*) — cohérent avec la branche MIMEApplication ci-dessous.
            part: MIMEBase = MIMEBase(main_type, sub_type, Name=safe_filename)
            part.set_payload(data)
            encoders.encode_base64(part)
        elif mime_type:
            part = MIMEApplication(data, _subtype=mime_type.split("/", 1)[1], Name=safe_filename)
        else:
            part = MIMEApplication(data, Name=safe_filename)
        part["Content-Disposition"] = f'attachment; filename="{safe_filename}"'
        msg.attach(part)


def _send_via_gmail_with_attachments(
    to_email: str,
    subject: str,
    body: str,
    attachments: list[tuple[str, bytes]],
) -> None:
    """Send a multipart email with attachments via Gmail API."""
    from app.services.gmail import GmailClient

    msg = MIMEMultipart()
    msg["To"] = _clean_header(to_email)
    msg["Subject"] = _clean_header(subject)
    msg.attach(MIMEText(body, "plain", "utf-8"))
    _attach_files(msg, attachments)

    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    GmailClient.from_db().send_message(raw)


def _send_via_smtp_with_attachments(
    to_email: str,
    subject: str,
    body: str,
    attachments: list[tuple[str, bytes]],
) -> bool:
    """Send a multipart email with attachments via SMTP. Returns success."""
    cfg = current_app.config
    msg = MIMEMultipart()
    msg["Subject"] = _clean_header(subject)
    msg["From"] = _clean_header(cfg["SMTP_FROM"])
    msg["To"] = _clean_header(to_email)
    msg.attach(MIMEText(body, "plain", "utf-8"))
    _attach_files(msg, attachments)

    try:
        with smtplib.SMTP(
            cfg["SMTP_HOST"], cfg["SMTP_PORT"], timeout=cfg["SMTP_TIMEOUT"]
        ) as server:
            if cfg["SMTP_USE_TLS"]:
                server.starttls()
            if cfg["SMTP_USER"]:
                server.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
            server.send_message(msg)
        logger.info("Email with attachment(s) sent via SMTP to %s", mask_email(to_email))
        return True
    except Exception:
        logger.exception(
            "Failed to send email with attachment(s) via SMTP to %s", mask_email(to_email)
        )
        return False
