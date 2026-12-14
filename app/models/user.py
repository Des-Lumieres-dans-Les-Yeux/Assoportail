"""User model — authentication, roles, and profile data."""

from __future__ import annotations

import enum
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import bcrypt
from flask_login import UserMixin
from sqlalchemy import Boolean, DateTime, Enum, Integer, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.extensions import db

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from app.models.member import Membership


class UserPermission(enum.StrEnum):
    """Granular permissions for portal modules."""

    MACHINES = "machines"
    EVENTS = "events"
    CENTERS = "centers"
    TASKS = "tasks"
    MEETINGS = "meetings"
    DOCUMENTS = "documents"
    MEMBERS = "members"
    TREASURY = "treasury"
    MAILBOX = "mailbox"
    MAILING = "mailing"
    SOCIAL = "social"
    POLLS = "polls"


BUREAU_DEFAULT_PERMISSIONS: frozenset[str] = frozenset(p.value for p in UserPermission)
_MEMBER_EXCLUDED = {UserPermission.TREASURY, UserPermission.MEMBERS, UserPermission.MAILING}
MEMBER_EXCLUDED_PERMISSIONS: frozenset[str] = frozenset(p.value for p in _MEMBER_EXCLUDED)
MEMBER_DEFAULT_PERMISSIONS: frozenset[str] = frozenset(
    p.value for p in UserPermission if p not in _MEMBER_EXCLUDED
)
# Spec 2026-12-10-rbac-soutiens R1 : le soutien n'a AUCUN droit granulaire
# (dashboard + adhésion propre uniquement).
SOUTIEN_DEFAULT_PERMISSIONS: frozenset[str] = frozenset()


class UserRole(enum.StrEnum):
    """User access role within the portal."""

    MEMBER = "member"
    BUREAU = "bureau"
    SOUTIEN = "soutien"


# Libellés français des rôles (spec 2026-12-10-rbac-soutiens R1, maquette 03).
USER_ROLE_LABELS: dict[UserRole, str] = {
    UserRole.BUREAU: "Bureau",
    UserRole.MEMBER: "Membre actif",
    UserRole.SOUTIEN: "Membre soutien",
}


class UserGender(enum.StrEnum):
    """User gender identity options."""

    MALE = "male"
    FEMALE = "female"
    OTHER = "other"
    NOT_SPECIFIED = "not_specified"


class TotpSecretError(RuntimeError):
    """The user is enrolled in 2FA but the stored TOTP secret is unusable.

    Callers must fail closed (refuse the operation) instead of falling back
    to no-crypto behaviour.
    """


class User(UserMixin, db.Model):  # ty: ignore[unsupported-base]  # MD-5 : metaclass FSA
    """An association member who can authenticate to the portal.

    Attributes:
        id: Primary key.
        email: Unique login email, stored lowercase.
        password_hash: Bcrypt hash of the user's password. Never stored in plain text.
        first_name: User's given name.
        last_name: User's family name.
        role: Access level — ``member``, ``bureau`` or ``soutien``.
        gender: Self-reported gender identity.
        phone: Optional contact phone number.
        address: Optional postal address.
        is_active: False for suspended or deleted accounts.
        must_change_password: True until the user sets a personal password
            (e.g. after account creation).
        created_at: UTC timestamp of account creation.
        updated_at: UTC timestamp of last modification.
    """

    __tablename__ = "users"
    __auditable__ = True

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, nullable=False, index=True)
    password_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)
    role: Mapped[UserRole] = mapped_column(
        Enum(UserRole, name="user_role", values_callable=lambda obj: [e.value for e in obj]),
        nullable=False,
        default=UserRole.MEMBER,
    )
    gender: Mapped[UserGender] = mapped_column(
        Enum(UserGender, name="user_gender", values_callable=lambda obj: [e.value for e in obj]),
        nullable=False,
        default=UserGender.NOT_SPECIFIED,
    )
    phone: Mapped[str | None] = mapped_column(String(30), nullable=True)
    address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    totp_secret_encrypted: Mapped[str | None] = mapped_column(
        "totp_secret", String(256), nullable=True, default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # SHA-256 of the currently valid password-reset token (one-time use).
    reset_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # SHA-256 of the single-use account-activation token (24 h); the plaintext
    # token only ever appears inside the emailed link.
    activation_token_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, default=None
    )
    activation_token_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Spec 2026-12-05-auth-lot1, MD-3: bumped on every password change. Each
    # session carries the version it was issued with; a mismatch closes the
    # session (and API tokens are revoked by the same change).
    session_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )

    memberships: Mapped[list[Membership]] = relationship(
        "Membership",
        back_populates="user",
        order_by="Membership.created_at.desc()",
        cascade="all, delete-orphan",
    )

    # ------------------------------------------------------------------
    # TOTP secret — encrypted at rest with Fernet
    # ------------------------------------------------------------------

    @property
    def totp_secret(self) -> str | None:
        """Decrypt and return the TOTP secret, or None if not enrolled.

        Raises:
            TotpSecretError: A secret is stored but cannot be decrypted —
                callers must fail closed instead of silently skipping 2FA.
        """
        raw = self.totp_secret_encrypted
        if not raw:
            return None
        value = None
        try:
            from app.services.gmail import decrypt_token

            data = decrypt_token(raw)
            value = data.get("totp") if isinstance(data, dict) else None
        except Exception:
            logger.debug("TOTP payload not decryptable as a dict for user %s", self.email)
        if value is None:
            # Backwards compat: legacy secrets stored unencrypted (pre-migration)
            if len(raw) <= 64 and raw.isalnum():
                return raw
        if not value:
            logger.warning("TOTP secret enrolled but undecryptable for user %s", self.email)
            raise TotpSecretError(f"TOTP secret undecryptable for user {self.id}")
        return value

    @property
    def totp_enrolled(self) -> bool:
        """True when a TOTP secret is stored (template-safe, never raises)."""
        return bool(self.totp_secret_encrypted)

    @totp_secret.setter
    def totp_secret(self, value: str | None) -> None:
        """Encrypt and store the TOTP secret, or clear it."""
        if value is None:
            self.totp_secret_encrypted = None
            return
        try:
            from app.services.gmail import encrypt_token

            self.totp_secret_encrypted = encrypt_token({"totp": value})
        except Exception:
            logger.warning("ENCRYPTION_KEYS not configured; storing TOTP secret as-is")
            self.totp_secret_encrypted = value

    # ------------------------------------------------------------------
    # Password management
    # ------------------------------------------------------------------

    @staticmethod
    def hash_password(password: str) -> str:
        """Return the bcrypt hash of *password* — no ORM side effect.

        Used by routes writing ``password_hash`` through a conditional UPDATE
        (activation, revue 2026-12-06 défaut 2) without touching the ORM object.
        """
        return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    def set_password(self, password: str) -> None:
        """Hash and store a plaintext password using bcrypt.

        Args:
            password: The plaintext password to hash.
        """
        self.password_hash = self.hash_password(password)

    def check_password(self, password: str) -> bool:
        """Verify a plaintext password against the stored bcrypt hash.

        Args:
            password: The plaintext password to verify.

        Returns:
            True if the password is correct, False otherwise.
        """
        return bcrypt.checkpw(password.encode("utf-8"), self.password_hash.encode("utf-8"))

    # ------------------------------------------------------------------
    # Convenience properties
    # ------------------------------------------------------------------

    @property
    def full_name(self) -> str:
        """User's full display name (first + last)."""
        return f"{self.first_name} {self.last_name}"

    @property
    def is_bureau(self) -> bool:
        """True if the user holds bureau-level access."""
        return self.role == UserRole.BUREAU

    @property
    def is_soutien(self) -> bool:
        """True if the user holds the soutien (supporter) role."""
        return self.role == UserRole.SOUTIEN

    def has_permission(self, permission: str | UserPermission) -> bool:
        """True si le rôle du compte donne accès à la catégorie *permission*.

        Les droits sont ceux du rôle (page « Droits par rôle », gérée par le
        bureau) : le bureau a tout, membre actif et membre soutien ont les
        catégories cochées pour leur rôle.
        """
        from app.models.role_permission import permissions_for_role

        perm_val = permission.value if isinstance(permission, UserPermission) else permission
        return perm_val in permissions_for_role(self.role)

    @property
    def effective_permissions(self) -> list[str]:
        """Catégories accordées au compte par son rôle (ordre de l'enum)."""
        from app.models.role_permission import permissions_for_role

        granted = permissions_for_role(self.role)
        return [p.value for p in UserPermission if p.value in granted]

    def __repr__(self) -> str:
        return f"<User {self.email} role={self.role.value}>"
