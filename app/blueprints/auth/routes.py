"""Authentication blueprint routes — login, logout, user creation (admin), password change, 2FA."""

import hashlib
import hmac
import json
import logging
import secrets
import time
import uuid
from datetime import UTC, datetime
from typing import cast

import redis
from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required, login_user, logout_user

from app.blueprints.auth import bp
from app.blueprints.auth.forms import ChangePasswordForm, CreateUserForm, LoginForm, TotpCodeForm
from app.decorators import bureau_required
from app.extensions import db, effective_client_ip, limiter
from app.models.user import TotpSecretError, User, UserRole
from app.security import safe_local_path

logger = logging.getLogger(__name__)

# Spec 2026-12-08 W6 (audit K3) : le compte SEUL n'est plus une clé de
# verrouillage — il était DoSable par quiconque connaît l'identifiant (5
# échecs depuis 2 IP verrouillaient le compte de la victime). La clé
# opérationnelle est le couple (compte, IP) : chaque IP ne verrouille que son
# propre couple, la victime reste connectable depuis ses autres adresses.
# Second compteur : le seau IP global (tous comptes confondus) rattrape la
# répartition d'échecs sur plusieurs comptes depuis une même adresse.
# Fenêtre GLISSANTE de 10 min (ZSET Redis : membre unique, score =
# horodatage, vieilles entrées éliminées à chaque écriture et lecture).
_PAIR_MAX_ATTEMPTS = 5
# Seau IP : 10 = 2× le seuil couple (autonomie documentée D-W6-1b, spec W6) —
# assez haut pour une IP partagée (NAT familial), assez bas pour bloquer une
# répartition d'échecs sur plusieurs comptes depuis une même adresse.
_IP_BLOCK_ATTEMPTS = 10
_LOCKOUT_WINDOW_SECONDS = 600  # 10 minutes

# Décision W6 2026-12-08 (D-W6-2) : fail-open — si Redis est injoignable, la
# vérification du verrouillage est sautée (portail associatif : la
# disponibilité prime ; risque résiduel couvert par le hachage des mots de
# passe, HTTPS et les logs). Le warning de panne est borné à 1 fois par
# heure pour ne pas noyer les journaux à chaque requête.
_REDIS_WARN_INTERVAL_SECONDS = 3600
_redis_down_warned_at: float | None = None


def _get_redis():
    """Return a Redis client from the rate-limiter storage URI."""
    uri = current_app.config.get("RATELIMIT_STORAGE_URI", "redis://localhost:6379/0")
    return redis.from_url(uri)


def _warn_redis_unavailable(operation: str) -> None:
    """Warning de panne Redis, borné à 1 émission par heure (D-W6-2).

    Le garde est un état de module : par processus, pas partagé entre workers
    (chaque worker émet au moins son propre warning — suffisant pour
    l'exploitation).
    """
    global _redis_down_warned_at
    now = time.monotonic()
    if _redis_down_warned_at is None or now - _redis_down_warned_at >= _REDIS_WARN_INTERVAL_SECONDS:
        _redis_down_warned_at = now
        logger.warning(
            "Redis indisponible (%s) — vérification du verrouillage sautée "
            "(fail-open, décision W6 2026-12-08)",
            operation,
        )


def _is_pair_locked_out(email: str, ip: str | None) -> bool:
    """True quand le couple (compte, IP) a vu ≥5 échecs dans la fenêtre glissante.

    Décision W6 2026-12-08 (audit K3) : la clé de verrouillage est le couple,
    jamais le compte seul — un compte n'est plus DoSable depuis une autre IP.
    Sans IP : pas de couple formable, pas de vérification (précédent MD-8 du
    rate-limiter : un repli partagerait un bucket entre clients). Fail-open
    sur panne Redis (D-W6-2).
    """
    if not ip:
        return False
    email = email.lower().strip()
    try:
        r = _get_redis()
        key = f"lockout:pair:{email}:{ip}"
        now = time.time()
        r.zremrangebyscore(key, 0, now - _LOCKOUT_WINDOW_SECONDS)
        return r.zcard(key) >= _PAIR_MAX_ATTEMPTS
    except Exception:
        _warn_redis_unavailable("vérification lockout couple (compte, IP)")
        return False


def _is_ip_blocked(ip: str | None) -> bool:
    """True quand une adresse réseau a atteint 10 échecs, tous comptes confondus.

    Seau IP global — il rattrape la répartition d'échecs sur plusieurs comptes
    depuis une même adresse, que les verrouillages par couple ne voient pas.
    Garde aussi le chemin réinitialisation (page neutre `reset_blocked.html`).
    Fail-open sur panne Redis (D-W6-2).
    """
    if not ip:
        return False
    try:
        r = _get_redis()
        key = f"lockout:ip:{ip}"
        now = time.time()
        r.zremrangebyscore(key, 0, now - _LOCKOUT_WINDOW_SECONDS)
        return r.zcard(key) >= _IP_BLOCK_ATTEMPTS
    except Exception:
        _warn_redis_unavailable("vérification blocage adresse IP")
        return False


def _record_failed_attempt(email: str, ip: str | None = None) -> None:
    """Enregistre un échec de connexion dans le couple (compte, IP) et le seau IP.

    Chaque engagement de verrouillage (seuil couple ou seuil IP atteint) est
    journalisé ici — avec l'identifiant et l'adresse, JAMAIS le mot de passe
    (D-W6-1d). Sans IP : pas d'enregistrement (précédent MD-8). Panne Redis :
    warning borné (D-W6-2) — un échec perdu pendant la panne est couvert par
    la fenêtre glissante de 10 min.
    """
    if not ip:
        return
    email = email.lower().strip()
    try:
        r = _get_redis()
        now = time.time()
        member = uuid.uuid4().hex
        pair_key = f"lockout:pair:{email}:{ip}"
        ip_key = f"lockout:ip:{ip}"
        pipe = r.pipeline()
        pipe.zadd(pair_key, {member: now})
        pipe.zremrangebyscore(pair_key, 0, now - _LOCKOUT_WINDOW_SECONDS)
        pipe.zcard(pair_key)
        pipe.expire(pair_key, _LOCKOUT_WINDOW_SECONDS)
        pipe.zadd(ip_key, {member: now})
        pipe.zremrangebyscore(ip_key, 0, now - _LOCKOUT_WINDOW_SECONDS)
        pipe.zcard(ip_key)
        pipe.expire(ip_key, _LOCKOUT_WINDOW_SECONDS)
        results = pipe.execute()
        pair_count: int = results[2]
        ip_count: int = results[5]
        if pair_count == _PAIR_MAX_ATTEMPTS:
            logger.warning(
                "Verrouillage engagé : compte %s depuis %s (%d échecs en %d min) "
                "— mot de passe jamais journalisé",
                email,
                ip,
                pair_count,
                _LOCKOUT_WINDOW_SECONDS // 60,
            )
        if ip_count == _IP_BLOCK_ATTEMPTS:
            logger.warning(
                "Blocage adresse engagé : %s (%d échecs tous comptes en %d min)",
                ip,
                ip_count,
                _LOCKOUT_WINDOW_SECONDS // 60,
            )
    except Exception:
        _warn_redis_unavailable("enregistrement des échecs de connexion")


def _clear_lockout(email: str, ip: str | None = None) -> None:
    """Un succès remet à zéro LE couple (compte, IP) qui a réussi — rien d'autre.

    Les couples des autres comptes et le seau IP ne sont jamais effacés :
    quiconque possède un compte ne doit pas pouvoir effacer le blocage de son
    adresse (revue 2026-12-06, décision conservée sous W6 ; le seau expire
    seul avec sa fenêtre glissante). Sans IP : rien à effacer.
    """
    if not ip:
        return
    email = email.lower().strip()
    try:
        r = _get_redis()
        r.delete(f"lockout:pair:{email}:{ip}")
    except Exception:
        logger.debug("Could not clear login lockout from Redis")


def _invalidate_sessions_and_tokens(user: User) -> None:
    """MD-3: every password change closes all sessions and revokes API tokens.

    Bumps the account's session version — sessions carrying an older version
    are refused by ``_enforce_session_version`` (app factory) — and revokes
    the account's API tokens. A caller keeping the current device connected
    re-stamps ``session["session_version"]`` right after.
    """
    user.session_version = (user.session_version or 0) + 1
    from app.models.api_token import ApiToken

    db.session.execute(
        db.update(ApiToken)
        .where(ApiToken.user_id == user.id, ApiToken.revoked.is_(False))
        .values(revoked=True)
    )


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def login():
    """Display and process the login form.

    Redirects authenticated users directly to the dashboard.
    Rate-limited to 10 attempts per minute per IP to prevent brute force.
    After login, users with must_change_password=True are redirected to
    the change-password page instead of the dashboard.
    """
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    form = LoginForm()
    if form.validate_on_submit():
        email_input = form.email.data.lower().strip()
        ip = effective_client_ip()

        # MD-2 + W6 (audit K3) : un couple verrouillé ou une adresse bloquée
        # est refusé avec le message générique EXACT du mot de passe erroné —
        # aucun signal distinct.
        if _is_ip_blocked(ip) or _is_pair_locked_out(email_input, ip):
            flash("Adresse email ou mot de passe incorrect.", "danger")
            return render_template("auth/login.html", form=form)

        user = db.session.execute(db.select(User).filter_by(email=email_input)).scalar_one_or_none()

        if user is None or not user.check_password(form.password.data):
            _record_failed_attempt(email_input, ip)
            flash("Adresse email ou mot de passe incorrect.", "danger")
            return render_template("auth/login.html", form=form)

        if not user.is_active:
            flash("Votre compte est désactivé. Contactez l'administrateur.", "warning")
            return render_template("auth/login.html", form=form)

        # If the user has 2FA enabled, go through the TOTP verification step
        # before calling login_user().
        try:
            has_totp = bool(user.totp_secret)
        except TotpSecretError:
            # Enrolled but the secret is undecryptable: fail closed — a
            # password-only login would silently remove the second factor.
            flash(
                "Vos paramètres 2FA sont incohérents : contactez l'administrateur "
                "pour réactiver l'authentification à deux facteurs.",
                "danger",
            )
            return render_template("auth/login.html", form=form)
        if has_totp:
            session["pending_2fa_user_id"] = user.id
            session["pending_2fa_remember"] = form.remember_me.data
            # Revue 2026-12-06, quatrième passage, correction 1 : la version
            # du compte au moment où le mot de passe a été validé est
            # tamponnée ; verify_2fa la compare à la version actuelle avant
            # d'ouvrir la session (un changement de mot de passe entre-temps
            # invalide l'attente).
            session["pending_2fa_version"] = user.session_version
            return redirect(url_for("auth.verify_2fa"))

        # W6 (D-W6-1c) : le succès remet à zéro LE couple (compte, IP) —
        # jamais les couples des autres comptes, jamais le seau IP (revue
        # 2026-12-06, point 2, conservé : le seau expire seul avec sa fenêtre).
        _clear_lockout(email_input, ip)
        user.last_login_at = datetime.now(UTC)
        db.session.commit()
        login_user(user, remember=form.remember_me.data)
        # MD-3: stamp the session with the account's current version.
        session["session_version"] = user.session_version

        if user.must_change_password:
            return redirect(url_for("auth.change_password"))

        next_page = safe_local_path(request.args.get("next"))

        return redirect(next_page or url_for("dashboard.index"))

    return render_template("auth/login.html", form=form)


@bp.route("/2fa", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def verify_2fa():
    """Second-factor verification step — entered after a valid password."""
    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    user_id = session.get("pending_2fa_user_id")
    if not user_id:
        return redirect(url_for("auth.login"))

    user = db.session.get(User, user_id)
    if user is None:
        session.pop("pending_2fa_user_id", None)
        session.pop("pending_2fa_remember", None)
        session.pop("pending_2fa_version", None)
        return redirect(url_for("auth.login"))

    # Revue 2026-12-06, quatrième passage, correction 1 : le mot de passe a
    # pu changer entre la validation et la vérification du code. La version
    # tamponnée à la validation doit correspondre à la version actuelle du
    # compte ; sinon l'attente est effacée et la personne revient à la
    # connexion — aucune session n'est ouverte depuis une attente antérieure
    # au dernier changement de mot de passe. (Le hook _enforce_session_version
    # efface déjà ces attentes avant chaque requête ; ce contrôle est une
    # défense en profondeur.)
    if session.get("pending_2fa_version") != user.session_version:
        session.pop("pending_2fa_user_id", None)
        session.pop("pending_2fa_remember", None)
        session.pop("pending_2fa_version", None)
        flash("Session expirée. Veuillez vous reconnecter.", "warning")
        return redirect(url_for("auth.login"))

    try:
        totp_secret = user.totp_secret
    except TotpSecretError:
        session.pop("pending_2fa_user_id", None)
        session.pop("pending_2fa_remember", None)
        session.pop("pending_2fa_version", None)
        flash(
            "Vos paramètres 2FA sont incohérents : contactez l'administrateur "
            "pour réactiver l'authentification à deux facteurs.",
            "danger",
        )
        return redirect(url_for("auth.login"))
    if not totp_secret:
        session.pop("pending_2fa_user_id", None)
        session.pop("pending_2fa_remember", None)
        session.pop("pending_2fa_version", None)
        return redirect(url_for("auth.login"))

    form = TotpCodeForm()
    if form.validate_on_submit():
        import pyotp

        totp = pyotp.TOTP(totp_secret)
        if totp.verify(form.code.data.strip(), valid_window=1):
            session.pop("pending_2fa_user_id", None)
            session.pop("pending_2fa_version", None)
            remember = session.pop("pending_2fa_remember", False)
            # W6 (D-W6-1c) : le succès (2FA comprise) remet à zéro le couple
            # (compte, IP de la vérification) — le seau IP n'est pas remis à
            # zéro (revue 2026-12-06, point 2, conservé).
            _clear_lockout(user.email, effective_client_ip())
            user.last_login_at = datetime.now(UTC)
            db.session.commit()
            login_user(user, remember=remember)
            # MD-3: stamp the session with the account's current version.
            session["session_version"] = user.session_version
            if user.must_change_password:
                return redirect(url_for("auth.change_password"))
            return redirect(url_for("dashboard.index"))
        flash("Code invalide. Vérifiez l'heure de votre appareil.", "danger")

    return render_template("auth/2fa.html", form=form)


@bp.route("/totp-setup", methods=["GET", "POST"])
@login_required
def setup_totp():
    """Set up TOTP 2FA for the current user.

    On GET: generates a new secret and shows the QR code.
    On POST: verifies the code and saves the secret.
    """
    import pyotp

    form = TotpCodeForm()

    if request.method == "GET":
        # Generate a fresh secret and store it in session until confirmed
        secret = pyotp.random_base32()
        session["totp_pending_secret"] = secret
    else:
        secret = session.get("totp_pending_secret")
        if not secret:
            flash("Session expirée. Recommencez.", "warning")
            return redirect(url_for("auth.setup_totp"))

    provisioning_uri = pyotp.TOTP(secret).provisioning_uri(
        name=current_user.email,
        issuer_name="Assoportail",
    )

    # Generate QR code as a base64-encoded SVG data URI
    qr_data_uri = _totp_qr_data_uri(provisioning_uri)

    # Step-up: replacing an already enrolled secret requires proving
    # possession of the current authenticator, so a hijacked session cannot
    # point the victim's 2FA at an attacker's device.
    if request.method == "POST" and current_user.totp_enrolled:
        old_secret = None
        try:
            old_secret = current_user.totp_secret
        except TotpSecretError:
            old_secret = None  # corrupt secret: no working 2FA to step up from
        if old_secret and not pyotp.TOTP(old_secret).verify(
            (form.current_code.data or "").strip(), valid_window=1
        ):
            flash("Code actuel invalide — la 2FA n'a pas été modifiée.", "danger")
            return render_template(
                "auth/totp_setup.html", form=form, secret=secret, qr_data_uri=qr_data_uri
            )

    if form.validate_on_submit():
        totp = pyotp.TOTP(secret)
        if totp.verify(form.code.data.strip(), valid_window=1):
            current_user.totp_secret = secret
            db.session.commit()
            session.pop("totp_pending_secret", None)
            flash("Authentification à deux facteurs activée.", "success")
            return redirect(url_for("dashboard.index"))
        flash("Code invalide. Scannez à nouveau et réessayez.", "danger")

    return render_template(
        "auth/totp_setup.html",
        form=form,
        secret=secret,
        qr_data_uri=qr_data_uri,
    )


@bp.route("/totp-disable", methods=["POST"])
@login_required
def disable_totp():
    """Disable TOTP 2FA for the current user.

    Step-up: requires a valid code from the currently enrolled
    authenticator, so a hijacked session cannot drop the second factor.
    """
    if not current_user.totp_enrolled:
        return redirect(url_for("dashboard.index"))

    import pyotp

    form = TotpCodeForm()
    if not form.validate():
        flash("Saisissez le code à 6 chiffres de votre authentificateur.", "danger")
        return redirect(url_for("dashboard.index"))
    try:
        totp = pyotp.TOTP(current_user.totp_secret)
    except TotpSecretError:
        flash(
            "Vos paramètres 2FA sont incohérents : contactez l'administrateur.",
            "danger",
        )
        return redirect(url_for("dashboard.index"))
    if not totp.verify(form.code.data.strip(), valid_window=1):
        flash("Code invalide — la 2FA n'a pas été désactivée.", "danger")
        return redirect(url_for("dashboard.index"))

    current_user.totp_secret = None
    db.session.commit()
    flash("Authentification à deux facteurs désactivée.", "info")
    return redirect(url_for("dashboard.index"))


@bp.route("/logout")
@login_required
def logout():
    """Log the current user out and redirect to the login page."""
    logout_user()
    flash("Vous avez été déconnecté.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/register", methods=["GET", "POST"])
@bureau_required
def create_user():
    """Create a new user account (bureau admins only).

    Spec MD-1: no temporary password is generated or sent. The account has
    no usable password; the person chooses one via a single-use activation
    link emailed to them.
    """
    form = CreateUserForm()
    if form.validate_on_submit():
        existing = db.session.execute(
            db.select(User).filter_by(email=form.email.data.lower().strip())
        ).scalar_one_or_none()

        if existing:
            flash("Cette adresse email est déjà utilisée.", "danger")
            return render_template("auth/register.html", form=form)

        role = UserRole.BUREAU if form.role.data == "bureau" else UserRole.MEMBER

        user = User(
            email=form.email.data.lower().strip(),
            first_name=form.first_name.data.strip(),
            last_name=form.last_name.data.strip(),
            role=role,
            must_change_password=True,
        )
        # Unusable password: nobody knows it until the activation link is used.
        user.set_password(secrets.token_urlsafe(32))

        from app.services.activation import queue_activation_email

        if not queue_activation_email(user):
            # Revue 2026-12-06, point 1 : aucun e-mail d'activation possible —
            # le compte serait inutilisable (mot de passe aléatoire inconnu,
            # aucun lien). On ne le crée pas. (Correction 3 du second passage :
            # False couvre aussi la panne du courtier de tâches.)
            flash(
                "Impossible d'envoyer l'e-mail d'activation (adresse du portail non "
                "configurée ou file de tâches indisponible) : le compte n'a pas été créé.",
                "danger",
            )
            return render_template("auth/register.html", form=form)
        db.session.add(user)
        db.session.commit()

        flash(
            f"Compte créé pour {user.full_name}. Un email avec un lien d'activation a été envoyé.",
            "success",
        )
        return redirect(url_for("members.list_members"))

    return render_template("auth/register.html", form=form)


@bp.route("/change-password", methods=["GET", "POST"])
@login_required
@limiter.limit("10 per minute")
def change_password():
    """Allow a logged-in user to change their password.

    Forced for all users whose must_change_password flag is True
    (typically after account creation by an admin).
    """
    form = ChangePasswordForm()
    if form.validate_on_submit():
        if not current_user.check_password(form.current_password.data):
            flash("Le mot de passe actuel est incorrect.", "danger")
            return render_template("auth/change_password.html", form=form)

        current_user.set_password(form.new_password.data)
        current_user.must_change_password = False
        # MD-3: every other session and every API token of the account is closed.
        # @login_required : current_user est un User authentifié.
        _invalidate_sessions_and_tokens(cast("User", current_user))
        db.session.commit()
        # The device that made the change stays connected.
        session["session_version"] = current_user.session_version

        flash("Votre mot de passe a été modifié avec succès.", "success")
        return redirect(url_for("dashboard.index"))

    return render_template("auth/change_password.html", form=form)


# ---------------------------------------------------------------------------
# Forgot / Reset password
# ---------------------------------------------------------------------------


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per minute")
def forgot_password():
    """Request a password reset email.

    Always shows a success message regardless of whether the email exists
    to prevent user enumeration.
    """
    from app.blueprints.auth.forms import ForgotPasswordForm

    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    form = ForgotPasswordForm()
    if form.validate_on_submit():
        email_input = form.email.data.lower().strip()
        user = db.session.execute(db.select(User).filter_by(email=email_input)).scalar_one_or_none()

        if user and user.is_active:
            token = _generate_reset_token(user.id)
            # MD-4: the link is built on TASK_BASE_URL, never on the request
            # Host; portal_url logs an error and returns None when unset.
            from app.tasks.utils import portal_url

            reset_url = portal_url("auth.reset_password", token=token)
            if reset_url is not None:
                # One-time use: record this token's hash; a new request
                # invalidates every earlier link. A fresh reset also
                # supersedes any pending activation link.
                user.reset_token_hash = hashlib.sha256(token.encode()).hexdigest()
                from app.services.activation import consume

                consume(user)
                db.session.commit()
                from app.tasks.notifications import send_password_reset_task

                send_password_reset_task.delay(user.id, reset_url)

        # Always show the same message to prevent user enumeration
        flash(
            "Si cette adresse est associée à un compte, un email de réinitialisation a été envoyé.",
            "info",
        )
        return redirect(url_for("auth.login"))

    return render_template("auth/forgot_password.html", form=form)


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def reset_password(token: str):
    """Reset password using a signed token.

    The token is valid for 30 minutes and contains the user ID plus a random
    part, signed with the application's SECRET_KEY via itsdangerous.
    """
    from app.blueprints.auth.forms import ResetPasswordForm

    if current_user.is_authenticated:
        return redirect(url_for("dashboard.index"))

    user_id = _verify_reset_token(token)
    if user_id is None:
        flash("Lien de réinitialisation invalide ou expiré.", "danger")
        return redirect(url_for("auth.forgot_password"))

    user = db.session.get(User, user_id)
    if user is None or not user.is_active:
        flash("Lien de réinitialisation invalide ou expiré.", "danger")
        return redirect(url_for("auth.forgot_password"))

    # One-time token: must match the recorded hash, so a used link or a link
    # superseded by a newer request is rejected.
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    if not user.reset_token_hash or not hmac.compare_digest(user.reset_token_hash, token_hash):
        flash("Lien de réinitialisation invalide ou expiré.", "danger")
        return redirect(url_for("auth.forgot_password"))

    # Revue 2026-12-06, troisième passage, corrections 1 et 4 : depuis une
    # adresse réseau bloquée (20 échecs), le formulaire n'est pas affiché —
    # page neutre au message exact (ni l'email ni le mot de passe n'ont été
    # fournis ; aucune information sur l'existence du compte) et lien vers la
    # page de connexion. Le refus est placé AVANT le UPDATE : ni mot de passe
    # changé, ni session fermée, ni compteur effacé.
    if _is_ip_blocked(effective_client_ip()):
        return render_template("auth/reset_blocked.html")

    form = ResetPasswordForm()
    if form.validate_on_submit():
        # Revue 2026-12-06, troisième passage, correction 1 : consommation
        # atomique — UPDATE conditionnel sur l'empreinte du jeton, même
        # méthode que pour activate. Deux soumissions simultanées : une seule
        # UPDATE trouve la ligne (l'autre attend le verrou de ligne, puis voit
        # l'empreinte effacée) ; la perdante est refusée sans changer le mot
        # de passe ni fermer de session.
        result = db.session.execute(
            db.update(User)
            .where(User.id == user.id, User.reset_token_hash == token_hash)
            .values(
                password_hash=User.hash_password(form.new_password.data),
                must_change_password=False,
                reset_token_hash=None,
                # The reset supersedes any pending activation link.
                activation_token_hash=None,
                activation_token_expires_at=None,
                updated_at=datetime.now(UTC),
            )
        )
        # MD-3 : UPDATE renvoie bien un CursorResult (rowcount à l'exécution) ;
        # les stubs SQLAlchemy élargissent vers Result.
        if result.rowcount == 0:  # ty: ignore[missing-attribute]
            # Jeton déjà consommé par une soumission parallèle.
            db.session.rollback()
            flash("Lien de réinitialisation invalide ou expiré.", "danger")
            return redirect(url_for("auth.forgot_password"))
        # MD-3: the reset closes every open session and revokes API tokens.
        _invalidate_sessions_and_tokens(user)
        db.session.commit()
        # W6 (D-W6-1c) : la réinitialisation réussie efface le couple
        # (compte, IP) — jamais le seau IP (revue 2026-12-06, second passage,
        # correction 1, conservé : il expire seul avec sa fenêtre glissante).
        _clear_lockout(user.email, effective_client_ip())
        flash("Votre mot de passe a été réinitialisé. Vous pouvez vous connecter.", "success")
        return redirect(url_for("auth.login"))

    return render_template("auth/reset_password.html", form=form)


def _generate_reset_token(user_id: int) -> str:
    """Generate a time-limited, signed password reset token.

    Revue 2026-12-06, troisième passage, correction 2 : le jeton porte une
    part aléatoire en plus de l'identifiant — la signature seule (horodatage
    à la seconde) était identique pour deux demandes dans la même seconde.
    """
    from itsdangerous import URLSafeTimedSerializer

    s = URLSafeTimedSerializer(current_app.config["SECRET_KEY"])
    return s.dumps([user_id, secrets.token_urlsafe(16)], salt="password-reset")


def _verify_reset_token(token: str, max_age: int = 1800) -> int | None:
    """Verify a password reset token. Returns user_id or None.

    Args:
        token: The signed token from the URL.
        max_age: Maximum token age in seconds (default 30 minutes).
    """
    from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

    s = URLSafeTimedSerializer(current_app.config["SECRET_KEY"])
    try:
        data = s.loads(token, salt="password-reset", max_age=max_age)
    except (BadSignature, SignatureExpired):
        return None
    # Jetons émis depuis la correction 2 : [user_id, part aléatoire].
    # Jetons antérieurs (validité 30 min) : user_id seul — acceptés pour ne
    # pas casser une réinitialisation en cours au déploiement.
    # Revue 2026-12-06, quatrième passage, correction 3 : le jeton est signé
    # mais son contenu n'est pas fiable — un contenu qui n'est pas un
    # identifiant entier strictement positif (chaîne, dictionnaire, booléen,
    # entier négatif ou nul) est refusé ici plutôt que propagé jusqu'à la
    # base de données (erreur 500).
    candidate = data[0] if isinstance(data, list | tuple) and data else data
    if isinstance(candidate, bool) or not isinstance(candidate, int) or candidate <= 0:
        return None
    return candidate


@bp.route("/reset-password-admin/<int:user_id>", methods=["POST"])
@bureau_required
def admin_reset_password(user_id: int):
    """Reset a user's password (bureau admins only).

    Spec MD-1: the old password becomes unusable (random hash) and the
    person picks a new one via a single-use activation link — no password
    is ever sent.
    """
    user = db.session.get(User, user_id)
    if user is None:
        abort(404)

    user.set_password(secrets.token_urlsafe(32))
    user.must_change_password = True
    user.reset_token_hash = None
    # MD-3: the bureau reset closes every session and revokes API tokens.
    _invalidate_sessions_and_tokens(user)

    from app.services.activation import queue_activation_email

    if not queue_activation_email(user):
        # Revue 2026-12-06, point 1 : annuler la réinitialisation (rollback) —
        # sinon le compte aurait un mot de passe aléatoire inconnu et aucun
        # lien d'activation pour le remplacer. (Correction 3 du second passage :
        # False couvre aussi la panne du courtier de tâches.)
        db.session.rollback()
        flash(
            "Impossible d'envoyer l'e-mail d'activation (adresse du portail non "
            "configurée ou file de tâches indisponible) : le compte n'a pas été réinitialisé.",
            "danger",
        )
        return redirect(url_for("members.detail", user_id=user_id))
    db.session.commit()
    flash(
        f"Compte de {user.full_name} réinitialisé. "
        "Un email avec un lien d'activation a été envoyé.",
        "success",
    )
    return redirect(url_for("members.detail", user_id=user.id))


# ---------------------------------------------------------------------------
# Account activation (spec MD-1)
# ---------------------------------------------------------------------------


@bp.route("/activate/<token>", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def activate(token: str):
    """Choose an account password via a single-use activation link.

    Unknown, expired or already-used tokens all get the same generic page
    proposing a new link — no information about account existence.
    On success the token is invalidated, must_change_password is cleared
    and the person is logged in.
    """
    from app.blueprints.auth.forms import ResetPasswordForm
    from app.services.activation import find_user

    user = find_user(token)
    if user is None:
        return render_template("auth/activate_invalid.html")

    form = ResetPasswordForm()
    if form.validate_on_submit():
        # Revue 2026-12-06, défaut 2 : consommation atomique — UPDATE
        # conditionnel sur l'empreinte du jeton. Deux soumissions
        # simultanées : une seule UPDATE trouve la ligne (l'autre attend le
        # verrou de ligne, puis voit l'empreinte effacée) ; la perdante
        # reçoit la page « lien plus valable » sans écraser le mot de passe
        # de la gagnante.
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        result = db.session.execute(
            db.update(User)
            .where(User.id == user.id, User.activation_token_hash == token_hash)
            .values(
                password_hash=User.hash_password(form.new_password.data),
                must_change_password=False,
                activation_token_hash=None,
                activation_token_expires_at=None,
                reset_token_hash=None,
                updated_at=datetime.now(UTC),
            )
        )
        # MD-3 : voir plus haut — CursorResult élargi vers Result par les stubs.
        if result.rowcount == 0:  # ty: ignore[missing-attribute]
            # Jeton déjà consommé par une soumission parallèle.
            db.session.rollback()
            return render_template("auth/activate_invalid.html")
        # Revue 2026-12-06, second passage, correction 2 : l'activation est un
        # changement de mot de passe — mêmes conséquences que les autres
        # chemins : version de session incrémentée (sessions ouvertes avant
        # l'activation fermées) et jetons d'API du compte révoqués, dans la
        # même transaction.
        version_before = user.session_version
        _invalidate_sessions_and_tokens(user)
        # Revue 2026-12-06, troisième passage, correction 5 : l'UPDATE
        # conditionnel passe par l'API Core de SQLAlchemy, qui ne déclenche
        # pas les événements mapper — ligne d'audit explicite, même format que
        # la ligne écrite pour un changement de mot de passe fait par la
        # personne (le mot de passe lui-même n'est jamais journalisé), avec
        # l'auteur : la personne qui détient le lien EST le titulaire du
        # compte (le visiteur n'est pas encore connecté à ce stade).
        from app.audit import AuditAction, AuditLog

        db.session.add(
            AuditLog(
                user_id=user.id,
                entity_type="users",
                entity_id=user.id,
                action=AuditAction.UPDATE,
                changes=json.dumps(
                    {
                        "must_change_password": {"old": True, "new": False},
                        "session_version": {"old": version_before, "new": user.session_version},
                    }
                ),
            )
        )
        db.session.commit()

        # W6 (D-W6-1c) : efface le couple (compte, IP) — jamais le seau IP.
        _clear_lockout(user.email, effective_client_ip())
        # Revue 2026-12-06, point 4 : un visiteur déjà connecté sur un autre
        # compte est déconnecté explicitement avant de connecter le compte
        # activé ; la valeur de retour de login_user est vérifiée.
        if current_user.is_authenticated and current_user.id != user.id:
            logout_user()
        if not login_user(user):
            flash("Votre compte est activé. Vous pouvez vous connecter.", "info")
            return redirect(url_for("auth.login"))
        # MD-3 + correction 2 : tamponner la session avec la version RELUE
        # (l'objet ORM est expiré par le commit — la valeur lue en base est
        # celle incrémentée par _invalidate_sessions_and_tokens).
        session["session_version"] = user.session_version
        flash("Votre compte est activé. Vous êtes connecté(e).", "success")
        return redirect(url_for("dashboard.index"))

    return render_template(
        "auth/reset_password.html",
        form=form,
        page_title="Activer mon compte",
        button_label="Activer le compte",
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _totp_qr_data_uri(provisioning_uri: str) -> str:
    """Return a base64-encoded SVG data URI for a TOTP provisioning URI QR code."""
    import base64
    import io

    import qrcode
    import qrcode.image.svg as qrsvg

    factory = qrsvg.SvgPathImage
    img = qrcode.make(provisioning_uri, image_factory=factory, box_size=8, border=2)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode()
    return f"data:image/svg+xml;base64,{b64}"
