"""Flask configuration classes for development, production, and testing."""

import ipaddress
import os
from datetime import timedelta
from urllib.parse import urlsplit


class Config:
    """Shared base configuration."""

    SECRET_KEY: str = os.environ.get("SECRET_KEY", "dev-secret-key-change-me")
    WTF_CSRF_SECRET_KEY: str = os.environ.get("WTF_CSRF_SECRET_KEY", "dev-csrf-key-change-me")

    # Session cookie security
    SESSION_COOKIE_SECURE: bool = True
    SESSION_COOKIE_HTTPONLY: bool = True
    SESSION_COOKIE_SAMESITE: str = "Lax"
    PERMANENT_SESSION_LIFETIME: int = 86400  # 24 hours
    # Spec 2026-12-05-auth-lot1, MD-5 : « Se souvenir de moi » — 30 jours
    # (flask_login défaut : 365 jours).
    REMEMBER_COOKIE_DURATION: timedelta = timedelta(days=30)
    # Revue 2026-12-06, second passage, correction 4 : le cookie remember a
    # les mêmes protections que le cookie de session — sinon il rouvre une
    # session pendant 30 jours sans Secure ni SameSite.
    REMEMBER_COOKIE_SECURE: bool = True
    REMEMBER_COOKIE_SAMESITE: str = "Lax"

    SQLALCHEMY_TRACK_MODIFICATIONS: bool = False
    SQLALCHEMY_ENGINE_OPTIONS: dict = {
        "pool_size": int(os.environ.get("DB_POOL_SIZE", 10)),
        "pool_recycle": 1800,
        "pool_pre_ping": True,
    }

    # Rate limiting (Redis backend shared with Celery)
    RATELIMIT_STORAGE_URI: str = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    RATELIMIT_DEFAULT: str = "2000 per day;500 per hour"
    # Spec 2026-12-05-auth-lot1, §7 : un stockage indisponible ne doit jamais
    # bloquer les requêtes — repli en mémoire + erreurs avalées (journalisées).
    RATELIMIT_SWALLOW_ERRORS: bool = True
    RATELIMIT_IN_MEMORY_FALLBACK_ENABLED: bool = True

    # File uploads
    UPLOAD_FOLDER: str = os.environ.get("UPLOAD_FOLDER", "/data/uploads")

    # Google OAuth2 / Gmail / Drive integration
    GMAIL_CREDENTIALS_FILE: str = os.environ.get("GMAIL_CREDENTIALS_FILE", "/data/credentials.json")
    GMAIL_POLL_INTERVAL: int = int(os.environ.get("GMAIL_POLL_INTERVAL", 300))
    GOOGLE_SHARED_DRIVE_ID: str = os.environ.get("GOOGLE_SHARED_DRIVE_ID", "")
    # Comma-separated list of base64url-encoded Fernet keys (newest first for key rotation)
    ENCRYPTION_KEYS: list[str] = [k for k in os.environ.get("ENCRYPTION_KEYS", "").split(",") if k]
    MAILING_RATE_LIMIT: int = int(os.environ.get("MAILING_RATE_LIMIT", 100))
    # Emails sent back-to-back per task invocation before rescheduling the next
    # batch. Keeps each task short so it can never hit its time limit mid-send.
    MAILING_BATCH_SIZE: int = int(os.environ.get("MAILING_BATCH_SIZE", 10))
    MAX_UPLOAD_PHOTO: int = int(os.environ.get("MAX_UPLOAD_PHOTO", 10 * 1024 * 1024))
    MAX_UPLOAD_VIDEO: int = int(os.environ.get("MAX_UPLOAD_VIDEO", 50 * 1024 * 1024))
    # Public volunteer portal (token-gated, no login): video size cap. Photos reuse
    # MAX_UPLOAD_PHOTO. That route caps its own request body at
    # max(photo, video) + 1 MB, independently of MAX_CONTENT_LENGTH (1 GB, tombola).
    MAX_UPLOAD_VOLUNTEER_VIDEO: int = int(
        os.environ.get("MAX_UPLOAD_VOLUNTEER_VIDEO", 50 * 1024 * 1024)
    )
    MAX_UPLOAD_DOCUMENT: int = int(os.environ.get("MAX_UPLOAD_DOCUMENT", 20 * 1024 * 1024))
    # Tombola media videos can be up to 1 GB (cover videos, ceremony recordings, etc.)
    MAX_UPLOAD_TOMBOLA_VIDEO: int = int(
        os.environ.get("MAX_UPLOAD_TOMBOLA_VIDEO", 1024 * 1024 * 1024)
    )
    # Flask uses MAX_CONTENT_LENGTH to reject oversized requests before they reach the app.
    # Set to 1 GB to accommodate tombola media video uploads.
    MAX_CONTENT_LENGTH: int = int(os.environ.get("MAX_CONTENT_LENGTH", 1024 * 1024 * 1024))

    # Base URL used by Celery workers to build external URLs (url_for _external=True).
    # Workers run outside any HTTP request, so Flask cannot derive the host from headers.
    # Set to the main portal origin, e.g. "https://portail.deslumieresdanslesyeux.fr".
    TASK_BASE_URL: str = os.environ.get("TASK_BASE_URL", "http://localhost")

    # Base URL for public-facing links sent in emails (feedback, signalement,
    # volunteer confirmation…). These forms may be proxied via a dedicated
    # subdomain (e.g. "https://demande.deslumieresdanslesyeux.fr").
    # Falls back to TASK_BASE_URL when not set.
    LINKS_EXTERNAL_URL: str = os.environ.get("LINKS_EXTERNAL_URL", "")

    # SMTP email delivery
    SMTP_HOST: str = os.environ.get("SMTP_HOST", "localhost")
    SMTP_PORT: int = int(os.environ.get("SMTP_PORT", 587))
    SMTP_USER: str = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD: str = os.environ.get("SMTP_PASSWORD", "")
    SMTP_FROM: str = os.environ.get("SMTP_FROM", "noreply@assoportail.fr")
    SMTP_USE_TLS: bool = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"
    SMTP_TIMEOUT: int = int(os.environ.get("SMTP_TIMEOUT", 30))

    # Initial admin account (created on first run)
    ADMIN_EMAIL: str = os.environ.get("ADMIN_EMAIL", "")
    ADMIN_PASSWORD: str = os.environ.get("ADMIN_PASSWORD", "")

    # Social Publishing — Meta (Facebook + Instagram)
    FACEBOOK_APP_ID: str = os.environ.get("FACEBOOK_APP_ID", "")
    FACEBOOK_APP_SECRET: str = os.environ.get("FACEBOOK_APP_SECRET", "")
    # Social Publishing — LinkedIn
    LINKEDIN_CLIENT_ID: str = os.environ.get("LINKEDIN_CLIENT_ID", "")
    LINKEDIN_CLIENT_SECRET: str = os.environ.get("LINKEDIN_CLIENT_SECRET", "")
    # LinkedIn versions REST APIs monthly (YYYYMM) and sunsets them after ~1 year.
    # Bump this when calls start returning 426 Upgrade Required.
    LINKEDIN_API_VERSION: str = os.environ.get("LINKEDIN_API_VERSION", "202605")
    SOCIAL_IMAGE_QUALITY: int = int(os.environ.get("SOCIAL_IMAGE_QUALITY", 85))
    SOCIAL_MAX_IMAGES_PER_POST: int = int(os.environ.get("SOCIAL_MAX_IMAGES_PER_POST", 10))

    # HelloAsso API v5 — OAuth2 client credentials
    # (spec 2026-12-09-helloasso-integration §5 P1). Le client est créé dans
    # l'administration HelloAsso de l'asso (privilèges AccessPublicData,
    # AccessTransactions, Checkout).
    HELLOASSO_CLIENT_ID: str = os.environ.get("HELLOASSO_CLIENT_ID", "")
    HELLOASSO_CLIENT_SECRET: str = os.environ.get("HELLOASSO_CLIENT_SECRET", "")
    HELLOASSO_ORGANIZATION_SLUG: str = os.environ.get("HELLOASSO_ORGANIZATION_SLUG", "")
    # Optionnel — défaut prod ; sandbox : https://api.helloasso-sandbox.com/v5.
    # L'endpoint OAuth2 de token en est dérivé (schéma + hôte + /oauth2/token).
    HELLOASSO_BASE_URL: str = os.environ.get("HELLOASSO_BASE_URL", "https://api.helloasso.com/v5")
    # Optionnel — date ISO (AAAA-MM-JJ) de départ du premier run (pas de
    # backfill : mettre la date de mise en service). Ensuite la synchro est
    # incrémentale : le watermark en base (helloasso_sync_state, MD-2) est
    # prioritaire sur ce flag (spec §5 P2, MD-3).
    HELLOASSO_SYNC_FROM: str = os.environ.get("HELLOASSO_SYNC_FROM", "")

    # Web Push notifications (VAPID)
    # Generate with: flask vapid-keys
    VAPID_PUBLIC_KEY: str = os.environ.get("VAPID_PUBLIC_KEY", "")
    # PEM private key — newlines may be stored as literal \n in the env var
    VAPID_PRIVATE_KEY_PEM: str = os.environ.get("VAPID_PRIVATE_KEY_PEM", "")
    VAPID_CLAIMS_EMAIL: str = os.environ.get("VAPID_CLAIMS_EMAIL", "")

    # Talisman keyword arguments unpacked in create_app()
    TALISMAN_FORCE_HTTPS: bool = False
    # Origin allowed to embed the vitrine pages in an iframe (e.g. the
    # association's WordPress site). No other page is frameable.
    WORDPRESS_URL: str = os.environ.get("WORDPRESS_URL", "")
    _FRAME_ANCESTORS_EXTRA: list = []
    if WORDPRESS_URL:
        if "https://www." in WORDPRESS_URL:
            _FRAME_ANCESTORS_EXTRA = [
                WORDPRESS_URL,
                WORDPRESS_URL.replace("https://www.", "https://"),
            ]
        else:
            _FRAME_ANCESTORS_EXTRA = [
                WORDPRESS_URL,
                WORDPRESS_URL.replace("https://", "https://www."),
            ]
    TALISMAN_CSP: dict = {
        "default-src": "'self'",
        "script-src": ["'self'", "https://cdn.jsdelivr.net", "https://unpkg.com"],
        "style-src": [
            "'self'",
            "https://cdn.jsdelivr.net",
            "https://unpkg.com",
            "'sha256-bsV5JivYxvGywDAZ22EZJKBFip65Ng9xoJVLbBg7bdo='",
            "'sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU='",
        ],
        "style-src-attr": "'unsafe-inline'",
        "font-src": ["'self'", "https://cdn.jsdelivr.net", "data:"],
        "img-src": [
            "'self'",
            "data:",
            "blob:",
            "https://drive.google.com",
            "https://*.googleusercontent.com",
            "https://*.usercontent.google.com",
            "https://*.tile.openstreetmap.org",
            "https://unpkg.com",
        ],
        "connect-src": ["'self'", "https://cdn.jsdelivr.net", "https://unpkg.com"],
        "worker-src": "'self'",
        # Site-wide framing is self-only; the WordPress origin is granted to
        # the vitrine pages alone (VITRINE_TALISMAN_CSP below).
        "frame-ancestors": "'self'",
    }
    # CSP for the public vitrine pages: the global one plus the documented
    # WordPress iframe origin (README: "Origine iframe autorisée pour la vitrine").
    VITRINE_TALISMAN_CSP: dict = {
        **TALISMAN_CSP,
        "frame-ancestors": ["'self'", *_FRAME_ANCESTORS_EXTRA],
    }


class DevelopmentConfig(Config):
    """Development configuration — debug mode, local PostgreSQL."""

    DEBUG: bool = True
    SESSION_COOKIE_SECURE: bool = False  # no HTTPS in dev
    # Revue 2026-12-06, troisième passage, correction 6 : « Se souvenir de moi »
    # doit fonctionner sur une instance de développement servie en HTTP —
    # même valeur que SESSION_COOKIE_SECURE (la production garde True via
    # Config). La référence dans le corps de classe suit tout changement
    # ultérieur de SESSION_COOKIE_SECURE dans cette classe.
    REMEMBER_COOKIE_SECURE: bool = SESSION_COOKIE_SECURE
    SQLALCHEMY_DATABASE_URI: str = os.environ.get(
        "DATABASE_URL",
        "postgresql://assoportail:devpassword@localhost:5432/assoportail_dev",
    )
    SQLALCHEMY_ECHO: bool = False  # set True locally to log SQL queries


# .env.example placeholder for the first-run admin: pasting the example file
# unmodified must not boot a production instance.
_ENV_EXAMPLE_ADMIN_DEFAULT = "change-me-immediately"


def _lisible_comme_nombre_hex(nom: str) -> bool:
    """True si le nom ENTIER peut être lu comme un nombre hexadécimal — règle
    C du durcissement de TASK_BASE_URL : le nom, privé de ses points, se lit
    comme un entier en base 16 (« 0x7f.0.0.1 » → 127.0.0.1 pour un résolveur
    qui lit les noms comme des nombres) ET contient au moins un chiffre. Un
    nom contenant une lettre hors de a-f n'est jamais concerné («
    cafe.example.org », « dead.example.org » sont légitimes)."""
    sans_points = nom.replace(".", "")
    if not any(c.isdigit() for c in sans_points):
        return False
    try:
        int(sans_points, 16)
    except ValueError:
        return False
    return True


class ProductionConfig(Config):
    """Production configuration — HTTPS enforced, no debug."""

    DEBUG: bool = False
    SQLALCHEMY_DATABASE_URI: str = os.environ.get("DATABASE_URL", "")
    TALISMAN_FORCE_HTTPS: bool = os.environ.get("TALISMAN_FORCE_HTTPS", "true").lower() == "true"

    def __init_subclass__(cls, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)

    @classmethod
    def _validate(cls) -> None:
        insecure_defaults = {
            "dev-secret-key-change-me",
            "dev-csrf-key-change-me",
            # .env.example placeholders: pasting the example file unmodified
            # must not boot a production instance.
            "change-me-to-a-long-random-string",
            "change-me-to-another-long-random-string",
            "",
            None,
        }
        if cls.SECRET_KEY in insecure_defaults:
            raise RuntimeError("SECRET_KEY must be set to a strong random value in production.")
        if cls.WTF_CSRF_SECRET_KEY in insecure_defaults:
            raise RuntimeError(
                "WTF_CSRF_SECRET_KEY must be set to a strong random value in production."
            )
        if not cls.ENCRYPTION_KEYS:
            raise RuntimeError("ENCRYPTION_KEYS must be set in production.")
        # Revue 2026-12-06, sixième passage : la forme acceptée est définie une
        # fois et tout le reste est refusé — plus d'énumération de cas (l'ancien
        # contrôle passait http://127.1, http://2130706433, http://%6cocalhost,
        # les barres obliques inverses et les ports invalides).
        refus = "TASK_BASE_URL must be set to the public portal URL in production."
        valeur = cls.TASK_BASE_URL
        if not isinstance(valeur, str):
            raise RuntimeError(refus)
        # Seuls les espaces (code 32) sont retirés aux extrémités : tout autre
        # caractère en bordure (U+202F par exemple) doit atteindre le contrôle
        # de caractères ci-dessous, pas être effacé silencieusement.
        valeur = valeur.strip(" ")
        if not valeur:
            raise RuntimeError(refus)
        for ch in valeur:
            if ch == "\\" or ch == "%" or ch == " ":
                # Règle B : plus aucun espace à l'intérieur de la valeur.
                raise RuntimeError(refus)
            if not 32 <= ord(ch) <= 126:
                # Règle A : seuls les caractères ASCII imprimables sont
                # acceptés — remplace l'ancien contrôle « Cc » / « ZERO WIDTH »
                # / « NO-BREAK SPACE » (couvre U+202F, U+2060, U+200B, U+FEFF…).
                raise RuntimeError(refus)
        try:
            parts = urlsplit(valeur)
            host = parts.hostname
            port = parts.port
        except ValueError:
            raise RuntimeError(refus) from None
        if parts.scheme not in {"http", "https"} or parts.username or parts.password:
            raise RuntimeError(refus)
        if port is not None and not 0 < port <= 65535:
            raise RuntimeError(refus)
        if not host:
            raise RuntimeError(refus)
        # Le point final d'un nom qualifié est une écriture DNS courante : il
        # est retiré AVANT toutes les vérifications de forme (étiquettes,
        # présence d'un point, caractère, nom lisible comme un nombre). Les
        # adresses IP suivent le même traitement (127.0.0.1. est la boucle
        # locale). La valeur enregistrée conserve le point final.
        host = host[:-1] if host.endswith(".") else host
        if host == "localhost" or host.endswith(".localhost"):
            raise RuntimeError(refus)
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            addr = None
        if addr is not None:
            # Ramenage d'une IPv4 incluse dans une IPv6 (::ffff:a.b.c.d) à
            # l'IPv4 qu'elle transporte — son rôle réel : ACCEPTER une adresse
            # IPv4 publique écrite en IPv6 ([::ffff:93.184.216.34]) ; sans lui,
            # is_reserved classe ::ffff:x en réservée et la refuse.
            if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
                addr = addr.ipv4_mapped
            if (
                addr.is_loopback
                or addr.is_unspecified
                or addr.is_link_local
                or addr.is_multicast
                or addr.is_reserved
            ):
                raise RuntimeError(refus)
        else:
            # Nom : lettres, chiffres, tiret et point uniquement, au moins un
            # point, aucune étiquette vide ni commençant ou finissant par un
            # tiret.
            if not all(c.isalpha() or c.isdigit() or c in "-." for c in host):
                raise RuntimeError(refus)
            if "." not in host:
                raise RuntimeError(refus)
            if any(
                not etiquette or etiquette.startswith("-") or etiquette.endswith("-")
                for etiquette in host.split(".")
            ):
                raise RuntimeError(refus)
            # Règle C : le nom ENTIER ne doit pas pouvoir être lu comme un
            # nombre — privé de ses points, il se lit comme un entier en base
            # 16 et contient au moins un chiffre (« 0x7f.0.0.1 » → 127.0.0.1
            # pour un résolveur qui lit les noms comme des nombres).
            if _lisible_comme_nombre_hex(host):
                raise RuntimeError(refus)
        cls.TASK_BASE_URL = valeur
        if not cls.SQLALCHEMY_DATABASE_URI:
            raise RuntimeError("DATABASE_URL must be set in production.")
        redis_url = cls.RATELIMIT_STORAGE_URI or ""
        if "changeme" in redis_url or "redis://:@" in redis_url:
            raise RuntimeError(
                "REDIS_PASSWORD must be set to a strong value in production "
                "(it is embedded in REDIS_URL)."
            )
        if cls.ADMIN_PASSWORD == _ENV_EXAMPLE_ADMIN_DEFAULT:
            # .env.example placeholder: the seeded first-run admin would have
            # a publicly known password.
            raise RuntimeError("ADMIN_PASSWORD must be changed in production.")


class TestingConfig(Config):
    """Testing configuration — CSRF disabled, rate limiting disabled."""

    TESTING: bool = True
    SESSION_COOKIE_SECURE: bool = False
    # Correction 4 : le client de test ne fait pas de HTTPS (comme
    # SESSION_COOKIE_SECURE, ci-dessus).
    REMEMBER_COOKIE_SECURE: bool = False
    WTF_CSRF_ENABLED: bool = False
    RATELIMIT_ENABLED: bool = False
    SQLALCHEMY_DATABASE_URI: str = os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql://assoportail:devpassword@localhost:5432/assoportail_test",
    )
    TALISMAN_FORCE_HTTPS: bool = False
    TALISMAN_CSP: dict = {}  # type: ignore[assignment]
    UPLOAD_FOLDER: str = os.path.join(os.path.dirname(__file__), "..", "tests", "uploads_tmp")
    # Use a static test key (valid base64url-encoded 32-byte Fernet key)
    ENCRYPTION_KEYS: list[str] = ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="]


config_by_name: dict[str, type[Config]] = {
    "dev": DevelopmentConfig,
    "development": DevelopmentConfig,
    "prod": ProductionConfig,
    "production": ProductionConfig,
    "test": TestingConfig,
    "testing": TestingConfig,
}
