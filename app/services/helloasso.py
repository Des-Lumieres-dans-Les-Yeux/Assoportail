"""HelloAsso API client and membership synchronisation service.

HelloAsso is the French payment platform used by associations.
This module provides:
  - Pydantic schemas for HelloAsso API v5 response payloads
  - A thin HTTP client (HelloAssoClient) for the REST API, authenticated
    with OAuth2 client credentials — access_token caché (Redis), refresh_token
    rotatif persisté chiffré (spec 2026-12-09-helloasso-integration §5 P1)
  - sync_helloasso_memberships(): fetches orders and upserts local Membership rows

Usage (from a Celery task or Flask shell)::

    from flask import current_app
    from app.services.helloasso import sync_helloasso_memberships

    created = sync_helloasso_memberships(
        client_id=current_app.config["HELLOASSO_CLIENT_ID"],
        client_secret=current_app.config["HELLOASSO_CLIENT_SECRET"],
        org_slug=current_app.config["HELLOASSO_ORGANIZATION_SLUG"],
    )
"""

import dataclasses
import logging
import secrets
import string
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from flask import current_app, url_for
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.extensions import db
from app.models.member import Membership, MembershipSource
from app.models.tombola import Tombola, TombolaTicket
from app.models.user import (
    MEMBER_DEFAULT_PERMISSIONS,
    SOUTIEN_DEFAULT_PERMISSIONS,
    USER_ROLE_LABELS,
    User,
    UserRole,
)

if TYPE_CHECKING:
    from app.models.helloasso import HelloAssoPendingReason

logger = logging.getLogger(__name__)

MEMBERSHIP_DURATION_DAYS = 365

# MD-2 (spec §5 P1.3) : cache de l'access_token dans Redis — TTL ~25 min,
# strictement inférieur à l'expiration du token (expires_in = 1800 s, spec §3) :
# le cache expire toujours avant le token, qui est alors ré-obtenu avant usage.
TOKEN_CACHE_KEY = "helloasso:access_token"  # noqa: S105 — nom de clé Redis, pas un secret
TOKEN_CACHE_TTL_SECONDS = 25 * 60

# Docs HelloAsso (spec §3) : refresh_token valide 1 mois et rotatif (chaque
# refresh renvoie un nouveau token). L'API ne renvoie pas son expiration —
# TTL dérivé de la doc, calculé à la persistance.
REFRESH_TOKEN_TTL_DAYS = 30


# ---------------------------------------------------------------------------
# Pydantic schemas — HelloAsso API v5 shapes
# ---------------------------------------------------------------------------


class HelloAssoPayer(BaseModel):
    """Payer info embedded in a HelloAsso order."""

    model_config = ConfigDict(populate_by_name=True)

    # Hotfix 2026-12-10 R1 (défensif) : absent d'un jour l'email du payeur ne
    # doit plus bloquer la page entière (même mécanique que HelloAssoItemUser).
    email: str | None = None
    first_name: str = Field(alias="firstName")
    last_name: str = Field(alias="lastName")


class HelloAssoOrderRef(BaseModel):
    """Order reference embedded in a HelloAsso item."""

    id: int
    date: datetime
    payer: HelloAssoPayer


class HelloAssoItemUser(BaseModel):
    """Beneficiary user attached to a HelloAsso order item."""

    model_config = ConfigDict(populate_by_name=True)

    # Hotfix 2026-12-10 R1 : l'API v5 (endpoint orders) ne renvoie PAS
    # l'email du bénéficiaire (constat prod 2026-12-10) → optionnel, repli
    # sur l'email du payeur (résolution R2).
    email: str | None = None
    first_name: str = Field(alias="firstName")
    last_name: str = Field(alias="lastName")


class HelloAssoItem(BaseModel):
    """A single purchasable item within a HelloAsso order.

    Attributes:
        id: Item identifier (unique within HelloAsso).
        amount: Price in centimes (e.g. 1500 = 15.00 €).
        state: Processing state — ``"Processed"``, ``"Refunded"``, ``"Cancelled"``, …
        type: Item type — ``"Membership"``, ``"Donation"``, ``"Payment"``, …
        order: Reference to the parent order.
        user: Beneficiary user (may differ from the payer).
        name: Product name (API v5 ``OrderItem.name``) — absent → None
            (spec P2b-1 R1, défensif : la classification soutien s'appuie
            dessus quand elle est configurée).
    """

    id: int
    amount: int
    state: str
    type: str
    order: HelloAssoOrderRef
    user: HelloAssoItemUser | None = None
    name: str | None = None

    @field_validator("amount", mode="before")
    @classmethod
    def amount_non_negative(cls, v: int) -> int:
        """Reject negative amounts — HelloAsso should never send them."""
        if v < 0:
            raise ValueError("item amount must be non-negative")
        return v


class HelloAssoPage(BaseModel):
    """One page of HelloAsso order items."""

    data: list[HelloAssoItem] = Field(default_factory=list)
    total_pages: int = Field(1, alias="totalPages")

    model_config = {"populate_by_name": True}


class HelloAssoForm(BaseModel):
    """Un formulaire de l'organisation (``GET /forms`` — FormLightModel, spec P4 §2).

    Seuls ``formType``/``formSlug`` sont nécessaires à la résolution
    (endpoint orders par formulaire) ; les autres champs sont optionnels
    (défensif : un champ absent ne doit pas faire échouer toute la page).
    """

    model_config = ConfigDict(populate_by_name=True)

    url: str | None = None
    form_type: str = Field(alias="formType")
    form_slug: str = Field(alias="formSlug")
    title: str | None = None
    state: str | None = None
    organization_slug: str | None = Field(default=None, alias="organizationSlug")


class HelloAssoFormsPage(BaseModel):
    """One page of HelloAsso forms (``GET /organizations/{org}/forms``)."""

    data: list[HelloAssoForm] = Field(default_factory=list)
    total_pages: int = Field(1, alias="totalPages")

    model_config = {"populate_by_name": True}


def _flatten_orders(raw: dict) -> tuple[list[dict], int]:
    """Aplatit les items sous leur commande + totalPages (forme API ``/orders``).

    Chaque item reçoit une référence ``order`` (id, date, payer) — même
    structure pour ``get_membership_items`` (synchro adhésions) et
    ``get_form_orders`` (import tombola, spec P4 R4.2).
    """
    flat_items: list[dict] = []
    pagination = raw.get("pagination", {})
    for order_data in raw.get("data", []):
        order_ref = {
            "id": order_data["id"],
            "date": order_data["date"],
            "payer": order_data.get("payer", {}),
        }
        for item_data in order_data.get("items", []):
            flat_items.append({**item_data, "order": order_ref})
    return flat_items, pagination.get("totalPages", 1)


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


class HelloAssoClient:
    """Thin HTTP client for HelloAsso API v5 (OAuth2 client credentials).

    L'access_token est obtenu/maintenu par ``_get_access_token`` (cache Redis,
    refresh_token rotatif chiffré, repli client_credentials) et injecté en
    Bearer par requête.

    Attributes:
        DEFAULT_BASE_URL: Root URL of the HelloAsso REST API (production).
        TIMEOUT: Request timeout in seconds.
    """

    DEFAULT_BASE_URL = "https://api.helloasso.com/v5"
    TIMEOUT = 15.0

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        org_slug: str,
        base_url: str | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._org_slug = org_slug
        self._base_url = (base_url or self.DEFAULT_BASE_URL).rstrip("/")

    @property
    def token_url(self) -> str:
        """OAuth2 token endpoint derived from BASE_URL (MD-1).

        Schéma + hôte + ``/oauth2/token`` : prod
        ``https://api.helloasso.com/v5`` → ``https://api.helloasso.com/oauth2/token`` ;
        sandbox de même (spec §3).
        """
        parts = urlsplit(self._base_url)
        return f"{parts.scheme}://{parts.netloc}/oauth2/token"

    def _auth_headers(self) -> dict[str, str]:
        """Headers de requête avec un Bearer OAuth2 valide (caché/refraîchi)."""
        return {
            "Authorization": f"Bearer {_get_access_token(self)}",
            "Accept": "application/json",
        }

    def get_membership_items(
        self,
        page_index: int = 1,
        page_size: int = 20,
        from_date: datetime | None = None,
    ) -> HelloAssoPage:
        """Fetch one page of membership order items from HelloAsso.

        Args:
            page_index: 1-based page number.
            page_size: Items per page (max 100).
            from_date: Only return items on or after this UTC datetime.

        Returns:
            Parsed HelloAssoPage containing items and total page count.

        Raises:
            httpx.HTTPStatusError: On non-2xx API responses.
        """
        params: dict[str, int | str] = {
            "pageIndex": page_index,
            "pageSize": page_size,
            "formType": "Membership",
        }
        if from_date:
            params["from"] = from_date.strftime("%Y-%m-%dT%H:%M:%S")

        url = f"{self._base_url}/organizations/{self._org_slug}/orders"

        with httpx.Client(timeout=self.TIMEOUT) as client:
            response = client.get(url, headers=self._auth_headers(), params=params)
            response.raise_for_status()
            raw = response.json()

        flat_items, total_pages = _flatten_orders(raw)
        return HelloAssoPage(
            data=[HelloAssoItem(**i) for i in flat_items],
            totalPages=total_pages,
        )

    def get_donation_items(
        self,
        page_index: int = 1,
        page_size: int = 20,
        from_date: datetime | None = None,
    ) -> HelloAssoPage:
        """Fetch one page of donation order items from HelloAsso (spec P3 MD-5).

        Même endpoint et mêmes paramètres que :meth:`get_membership_items`
        (``from`` + pagination), ``formType=Donation`` (filtre côté serveur).
        La méthode adhésions reste inchangée (protection non-régression).

        Raises:
            httpx.HTTPStatusError: On non-2xx API responses.
        """
        params: dict[str, int | str] = {
            "pageIndex": page_index,
            "pageSize": page_size,
            "formType": "Donation",
        }
        if from_date:
            params["from"] = from_date.strftime("%Y-%m-%dT%H:%M:%S")

        url = f"{self._base_url}/organizations/{self._org_slug}/orders"

        with httpx.Client(timeout=self.TIMEOUT) as client:
            response = client.get(url, headers=self._auth_headers(), params=params)
            response.raise_for_status()
            raw = response.json()

        flat_items, total_pages = _flatten_orders(raw)
        return HelloAssoPage(
            data=[HelloAssoItem(**i) for i in flat_items],
            totalPages=total_pages,
        )

    def get_forms(self, page_index: int = 1, page_size: int = 100) -> HelloAssoFormsPage:
        """Fetch one page of the organization's forms (spec P4 R4.1 — discovery).

        Liste paginée utilisée pour résoudre l'URL HelloAsso saisie par le
        bureau en un formulaire (match ``url`` puis ``formSlug``).

        Raises:
            httpx.HTTPStatusError: On non-2xx API responses.
        """
        params: dict[str, int] = {"pageIndex": page_index, "pageSize": page_size}
        url = f"{self._base_url}/organizations/{self._org_slug}/forms"

        with httpx.Client(timeout=self.TIMEOUT) as client:
            response = client.get(url, headers=self._auth_headers(), params=params)
            response.raise_for_status()
            raw = response.json()

        pagination = raw.get("pagination", {})
        return HelloAssoFormsPage(
            data=[HelloAssoForm(**f) for f in raw.get("data", [])],
            totalPages=pagination.get("totalPages", 1),
        )

    def get_form_orders(
        self,
        form_type: str,
        form_slug: str,
        page_index: int = 1,
        page_size: int = 100,
    ) -> HelloAssoPage:
        """Fetch one page of a form's orders (spec P4 R4.2).

        Items aplatis sous leur commande (même forme que ``/orders``) ;
        paramètres et conventions identiques à l'endpoint global.

        Raises:
            httpx.HTTPStatusError: On non-2xx API responses.
        """
        params: dict[str, int] = {"pageIndex": page_index, "pageSize": page_size}
        url = (
            f"{self._base_url}/organizations/{self._org_slug}/forms/{form_type}/{form_slug}/orders"
        )

        with httpx.Client(timeout=self.TIMEOUT) as client:
            response = client.get(url, headers=self._auth_headers(), params=params)
            response.raise_for_status()
            raw = response.json()

        flat_items, total_pages = _flatten_orders(raw)
        return HelloAssoPage(
            data=[HelloAssoItem(**i) for i in flat_items],
            totalPages=total_pages,
        )


# ---------------------------------------------------------------------------
# OAuth2 authentication (spec §5 P1.3 — MD-2 / MD-3)
# ---------------------------------------------------------------------------


def _get_fernet() -> MultiFernet:
    """Build a MultiFernet from the app's ENCRYPTION_KEYS config list.

    Même pattern que ``app.services.gmail._get_fernet`` (spec §5 P1.3 :
    pattern MultiFernet de ``google_app_credentials``).
    """
    keys = current_app.config.get("ENCRYPTION_KEYS", [])
    if not keys:
        raise RuntimeError("ENCRYPTION_KEYS is not configured. Add at least one Fernet key.")
    return MultiFernet([Fernet(k.encode()) for k in keys])


def _get_access_token(client: HelloAssoClient) -> str:
    """Return a valid ``access_token`` : cache Redis → refresh stocké → client_credentials.

    Ordre (spec §5 P1.3, MD-2/MD-3) :
      1. cache Redis (TTL 25 min < expiration du token 30 min) — hit : renvoyé ;
      2. ``refresh_token`` stocké (chiffré, rotatif) : tentative de refresh ;
         refusé (invalide/expiré) → repli sur client_credentials ;
      3. ``client_credentials`` (client_id + client_secret).

    Tout échange réussi renvoyant un ``refresh_token`` le persiste (rotation)
    et met l'``access_token`` en cache.
    """
    cached = _cache_get_token()
    if cached:
        return cached

    refresh_token = _load_stored_refresh_token()
    if refresh_token:
        try:
            data = _exchange_token(
                client,
                {
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client._client_id,
                    "client_secret": client._client_secret,
                },
            )
        except httpx.HTTPError as exc:
            # Refresh refusé (invalide/expiré côté serveur) : repli sur
            # client_credentials (spec §5 P1.3).
            logger.warning("HelloAsso refresh token refusé (%s) — repli client_credentials", exc)
        else:
            return _finish_token_exchange(data)

    data = _exchange_token(
        client,
        {
            "grant_type": "client_credentials",
            "client_id": client._client_id,
            "client_secret": client._client_secret,
        },
    )
    return _finish_token_exchange(data)


def _exchange_token(client: HelloAssoClient, grant: dict[str, str]) -> dict:
    """POST l'endpoint OAuth2 de token (corps form-encoded, RFC 6749).

    Raises:
        httpx.HTTPStatusError: on non-2xx responses (e.g. ``invalid_grant``).
    """
    response = httpx.post(client.token_url, data=grant, timeout=client.TIMEOUT)
    response.raise_for_status()
    return response.json()


def _finish_token_exchange(data: dict) -> str:
    """Persiste le refresh_token rotatif (si renvoyé) et cache l'access_token."""
    access_token = data["access_token"]
    new_refresh_token = data.get("refresh_token")
    if new_refresh_token:
        _persist_refresh_token(new_refresh_token)
    _cache_set_token(access_token)
    return access_token


def _persist_refresh_token(refresh_token: str) -> None:
    """Upsert la ligne unique ``helloasso_credentials`` avec le token chiffré.

    Le token est rotatif (chaque refresh renvoie un nouveau, spec §3) : la
    ligne est remplacée. Expiration = TTL documentée (1 mois) à partir de
    maintenant — l'API ne renvoie pas la sienne.
    """
    from app.models.helloasso import HelloAssoCredentials

    now = datetime.now(UTC)
    row = db.session.get(HelloAssoCredentials, 1)
    if row is None:
        row = HelloAssoCredentials(id=1)
        db.session.add(row)
    row.refresh_token_encrypted = _get_fernet().encrypt(refresh_token.encode()).decode()
    row.refresh_expires_at = now + timedelta(days=REFRESH_TOKEN_TTL_DAYS)
    row.updated_at = now
    db.session.commit()


def _load_stored_refresh_token() -> str | None:
    """Renvoie le refresh_token stocké (déchiffré), ou None si absent/expiré.

    Un refresh_token expiré (TTL documentée dépassée) n'est pas tenté : on
    va directement à client_credentials pour ne pas brûler un appel
    rate-limité (spec §3). Échec de déchiffrement (rotation de clés) → None
    lui aussi → repli client_credentials.
    """
    from app.models.helloasso import HelloAssoCredentials

    row = db.session.get(HelloAssoCredentials, 1)
    if row is None or row.refresh_expires_at <= datetime.now(UTC):
        return None
    try:
        return _get_fernet().decrypt(row.refresh_token_encrypted.encode()).decode()
    except InvalidToken:
        logger.warning("HelloAsso refresh token illisible (clé ?) — repli client_credentials")
        return None


def _cache_get_token() -> str | None:
    """Lit l'access_token en cache ; fail-open si Redis est indisponible (MD-2)."""
    import redis

    try:
        uri = current_app.config.get("RATELIMIT_STORAGE_URI", "redis://localhost:6379/0")
        value = redis.from_url(uri).get(TOKEN_CACHE_KEY)
        return value.decode() if value else None
    except Exception:
        logger.warning("Cache token HelloAsso illisible — repli sans cache", exc_info=True)
        return None


def _cache_set_token(access_token: str) -> None:
    """Cache l'access_token avec un TTL < expiration du token ; fail-open (MD-2)."""
    import redis

    try:
        uri = current_app.config.get("RATELIMIT_STORAGE_URI", "redis://localhost:6379/0")
        redis.from_url(uri).set(TOKEN_CACHE_KEY, access_token, ex=TOKEN_CACHE_TTL_SECONDS)
    except Exception:
        logger.warning("Cache token HelloAsso indisponible — non mis en cache", exc_info=True)


# ---------------------------------------------------------------------------
# Sync service
# ---------------------------------------------------------------------------


def _load_supporter_patterns() -> list[str]:
    """Lit les patterns « soutien » des réglages portail (spec P2b-1 R4/MD-B).

    Liste JSON de sous-chaînes, comparées en minuscules (insensibles à la
    casse, flexibles entre années : « soutien » capture « Membre de soutien
    2027 » puis « … 2028 »). Absents / vides / JSON illisible → liste vide :
    tout est traité comme actif (comportement P2 préservé par défaut).
    """
    import json

    from app.models.helloasso import HelloAssoSettings

    row = db.session.get(HelloAssoSettings, 1)
    raw = (row.supporter_patterns or "").strip() if row else ""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError:
        logger.warning(
            "HelloAsso : supporter_patterns illisible (%r) — tout traité comme actif", raw
        )
        return []
    if not isinstance(parsed, list):
        logger.warning(
            "HelloAsso : supporter_patterns n'est pas une liste JSON (%r) — tout actif", raw
        )
        return []
    return [p.strip().lower() for p in parsed if isinstance(p, str) and p.strip()]


def is_supporter_name(name: str | None, patterns: list[str]) -> bool:
    """True si ``name`` contient un des patterns soutien (insensible à la casse).

    Exposée pour la qualification manuelle (panel RBAC R7) : le rôle suggéré
    d'un item pending se déduit de ``item_name`` avec les mêmes motifs que la
    synchro. Patterns vides ou nom absent → False (défaut sûr : tout actif).
    """
    if not patterns or name is None:
        return False
    lowered = name.lower()
    return any(pattern in lowered for pattern in patterns)


def _is_supporter_item(item: HelloAssoItem, patterns: list[str]) -> bool:
    """Classifie un item Membership/Processed en soutien (spec P2b-1 R4).

    Patterns vides → False (tout actif). Sinon le nom (en minuscules) doit
    contenir une des patterns (elles aussi en minuscules) ; un nom absent
    alors que des patterns sont configurés → actif + warning (défensif R1).
    """
    if not patterns:
        return False
    if item.name is None:
        logger.warning(
            "HelloAsso : item %s sans nom alors que supporter_patterns est "
            "configuré — traité comme actif",
            item.id,
        )
        return False
    return is_supporter_name(item.name, patterns)


def _resolve_item_email(item: HelloAssoItem) -> str | None:
    """Résout l'email d'un item (spec hotfix 2026-12-10 R2).

    Chaîne : email du bénéficiaire (``item.user.email``) sinon email du
    payeur ; ``None`` si les deux sont absents — l'appelant ne doit alors
    PAS importer l'item et logge un warning explicite (ids commande + item).
    """
    if item.user is not None and item.user.email:
        return item.user.email
    return item.order.payer.email


def suggested_role_for_item_name(item_name: str | None) -> UserRole:
    """Rôle suggéré pour un item non importé (panel qualification, RBAC R7).

    Mêmes motifs que la synchro (``supporter_patterns`` des réglages portail)
    appliqués au nom du produit : motif trouvé → soutien, sinon membre actif.
    """
    if is_supporter_name(item_name, _load_supporter_patterns()):
        return UserRole.SOUTIEN
    return UserRole.MEMBER


def sync_helloasso_memberships(
    client_id: str,
    client_secret: str,
    org_slug: str,
    from_date: datetime | None = None,
) -> int:
    """Fetch HelloAsso membership orders and import them locally.

    Chemin UNIQUE (spec 2026-12-10-rbac-soutiens R3) : tout item
    ``Membership``/``Processed`` monte un compte ``User`` (EN ATTENTE,
    ``is_active=False``, mot de passe aléatoire) + une ``Membership``
    (source HELLOASSO, dédup par ``helloasso_item_id``). Le rôle est déduit
    des ``supporter_patterns`` : motif trouvé → ``UserRole.SOUTIEN`` +
    permissions vides, sinon → ``UserRole.MEMBER`` + permissions membre. Un
    compte DÉJÀ au portail garde son rôle (la synchro ne reclasse jamais).
    Chaque compte nouvellement créé déclenche un email « nouveau membre à
    qualifier » aux membres du bureau, enrichi du rôle suggéré (R3).

    Garde « commande ambiguë » (hotfix 2026-12-10 R4, étendue R3) : une
    commande portant ≥ 2 items adhérents (actifs ET soutien) dont au moins
    un sans ``user.email`` est ENTièrement skippee — l'email du payeur ne
    distingue pas deux personnes. Les items skippee sont PERSISTÉS dans
    ``helloasso_pending_items`` (R7) pour qualification bureau.

    Email resolution (hotfix R2) : email du bénéficiaire (``item.user.email``)
    sinon celui du payeur ; les deux absents → item non importé (warning
    nommé, ids commande + item) + ligne pending ``malformed`` (R7). Un item
    malformé (échec d'insert isolé) suit le même chemin : savepoint, warning,
    ligne pending ``malformed`` — le run continue.

    Anti-backfill (spec §5 P2, MD-3 ; spec P2b-1 R6/R7) : ``from_date`` résolu
    par priorité paramètre explicite > watermark stocké
    (``helloasso_sync_state``, MD-2) > ``helloasso_settings.start_date``
    (réglages portail) > flag ``HELLOASSO_SYNC_FROM`` > défaut 30 jours.
    Après un run ayant importé au moins un élément, le watermark avance à la
    date de commande MAX importée.

    Args:
        client_id: HelloAsso OAuth2 client ID (from ``.env``).
        client_secret: HelloAsso OAuth2 client secret (from ``.env``).
        org_slug: Organisation slug (from ``.env``).
        from_date: Lower bound for order date filtering. ``None`` → résolu
            comme ci-dessus (MD-3).

    Returns:
        Number of new Membership records created in this run.
    """
    from app.models.helloasso import HelloAssoPendingReason

    from_date = _resolve_from_date(from_date)
    supporter_patterns = _load_supporter_patterns()

    client = HelloAssoClient(
        client_id,
        client_secret,
        org_slug,
        base_url=current_app.config.get("HELLOASSO_BASE_URL") or None,
    )
    created = 0
    max_order_date: date | None = None
    new_members: list[tuple[User, str, str, UserRole]] = []
    page = 1

    while True:
        try:
            page_data = client.get_membership_items(
                page_index=page, page_size=20, from_date=from_date
            )
        except httpx.HTTPStatusError as exc:
            logger.error("HelloAsso API error (page %d): %s", page, exc)
            break
        except Exception:
            logger.exception("Unexpected error fetching HelloAsso page %d", page)
            break

        # Hotfix 2026-12-10 R4, étendue RBAC R3 : décompte PAR PAGE de TOUS
        # les items adhérents (actifs ET soutien — chemin unique). Une
        # commande à ≥ 2 adhérents dont au moins un sans ``user.email`` est
        # entièrement skippee : l'email du payeur ne distingue pas deux
        # personnes — aucun compte, aucun import partiel. Les items skippee
        # sont persistés (R7) pour qualification bureau.
        candidates_by_order: dict[int, list[HelloAssoItem]] = {}
        for candidate in page_data.data:
            if candidate.type != "Membership" or candidate.state != "Processed":
                continue
            candidates_by_order.setdefault(candidate.order.id, []).append(candidate)

        skip_orders: set[int] = set()
        for order_pk, candidates in candidates_by_order.items():
            if len(candidates) >= 2 and any(not (c.user and c.user.email) for c in candidates):
                skip_orders.add(order_pk)
                logger.warning(
                    "HelloAsso : commande %s — %d items adhérents sans email "
                    "bénéficiaire distinguable : import entièrement skippe "
                    "(qualification manuelle requise)",
                    order_pk,
                    len(candidates),
                )
                for skipped in candidates:
                    _persist_pending_item(skipped, HelloAssoPendingReason.AMBIGUOUS_ORDER)

        for item in page_data.data:
            if item.type != "Membership" or item.state != "Processed":
                continue

            order_id = str(item.order.id)

            if item.order.id in skip_orders:
                # Commande ambiguë — déjà warning + persistance pending au
                # pré-calcul de page : aucun import partiel.
                continue

            try:
                with db.session.begin_nested():
                    # Dédup PAR ITEM (hotfix R5) : une commande peut porter
                    # plusieurs adhérents ; un item déjà importé est sauté.
                    existing = db.session.execute(
                        db.select(Membership).filter_by(helloasso_item_id=item.id)
                    ).scalar_one_or_none()
                    if existing:
                        continue

                    # R2 (hotfix) : email du bénéficiaire sinon celui du
                    # payeur ; les deux absents → pas d'import (warning nommé)
                    # + ligne pending « malformed » (R7).
                    email = _resolve_item_email(item)
                    if email is None:
                        logger.warning(
                            "HelloAsso : item %s (commande %s) sans email "
                            "identifiable — non importé",
                            item.id,
                            order_id,
                        )
                        _persist_pending_item(item, HelloAssoPendingReason.MALFORMED)
                        continue

                    email = email.lower()
                    is_soutien = _is_supporter_item(item, supporter_patterns)

                    user = db.session.execute(
                        db.select(User).filter_by(email=email)
                    ).scalar_one_or_none()

                    is_new_user = False
                    if not user:
                        first = item.user.first_name if item.user else item.order.payer.first_name
                        last = item.user.last_name if item.user else item.order.payer.last_name
                        # Chemin unique (RBAC R3) : rôle déduit des motifs —
                        # soutien (permissions vides) sinon membre actif.
                        # Compte EN ATTENTE (is_active=False) : le bureau
                        # qualifie (rôle, activation) ; notification email en
                        # fin de run (_notify_bureau_new_members).
                        user = User(
                            email=email,
                            first_name=first,
                            last_name=last,
                            role=UserRole.SOUTIEN if is_soutien else UserRole.MEMBER,
                            is_active=False,
                        )
                        user.permissions = (
                            list(SOUTIEN_DEFAULT_PERMISSIONS)
                            if is_soutien
                            else list(MEMBER_DEFAULT_PERMISSIONS)
                        )
                        user.set_password(_random_password())
                        db.session.add(user)
                        db.session.flush()  # populate user.id before the FK insert
                        is_new_user = True

                    started = item.order.date.date()
                    membership = Membership(
                        user_id=user.id,
                        source=MembershipSource.HELLOASSO,
                        amount=Decimal(item.amount) / 100,
                        started_at=started,
                        expires_at=started + timedelta(days=MEMBERSHIP_DURATION_DAYS),
                        helloasso_order_id=order_id,
                        helloasso_item_id=item.id,
                        is_pending=False,
                    )
                    db.session.add(membership)
                    created += 1
                    if max_order_date is None or started > max_order_date:
                        max_order_date = started
                    if is_new_user:
                        new_members.append((user, f"{first} {last}", email, user.role))
                    logger.info(
                        "Imported HelloAsso membership for %s (order %s)",
                        email,
                        order_id,
                    )
            except Exception:
                # Un item malformé (ex. email trop long pour la colonne) ne
                # doit pas faire tomber tout le run : le savepoint ne défait
                # que cet item, puis la ligne est persistée « malformed »
                # (R7) et le suivant est traité normalement.
                logger.exception("Skipping malformed HelloAsso item (order %s)", order_id)
                try:
                    _persist_pending_item(item, HelloAssoPendingReason.MALFORMED)
                except Exception:
                    logger.exception(
                        "Persistance pending échouée (item %s, commande %s)",
                        item.id,
                        order_id,
                    )

        if page >= page_data.total_pages:
            break
        page += 1

    db.session.commit()
    _update_sync_watermark(max_order_date)
    _notify_bureau_new_members(new_members)
    return created


def _persist_pending_item(item: HelloAssoItem, reason: "HelloAssoPendingReason") -> None:
    """Persiste un item non importé dans ``helloasso_pending_items`` (R7).

    Dédup par ``helloasso_item_id`` (unique) : un re-run ne crée pas de
    doublon. Un item déjà importé (Membership présente) n'est jamais
    persisté. L'appelant committe (fin de run) ou le savepoint outer.
    """
    from app.models.helloasso import (
        HelloAssoPendingItem,
        HelloAssoPendingStatus,
    )

    already_imported = db.session.execute(
        db.select(Membership.id).filter_by(helloasso_item_id=item.id)
    ).first()
    if already_imported is not None:
        return
    existing = db.session.execute(
        db.select(HelloAssoPendingItem.id).filter_by(helloasso_item_id=item.id)
    ).first()
    if existing is not None:
        return
    beneficiary = item.user or item.order.payer
    db.session.add(
        HelloAssoPendingItem(
            helloasso_item_id=item.id,
            helloasso_order_id=str(item.order.id),
            first_name=beneficiary.first_name,
            last_name=beneficiary.last_name,
            amount=Decimal(item.amount) / 100,
            order_date=item.order.date.date(),
            item_name=item.name,
            reason=reason,
            status=HelloAssoPendingStatus.PENDING,
        )
    )


def _resolve_from_date(explicit: datetime | None) -> datetime:
    """Résout le départ de la fenêtre de synchro (spec §5 P2 MD-3 ; P2b-1 R7).

    Priorité : paramètre explicite > watermark stocké
    (``helloasso_sync_state``, MD-2) > ``helloasso_settings.start_date``
    (réglages portail — décision 2-a : le portail prime sur le flag env) >
    flag ``HELLOASSO_SYNC_FROM`` (date ISO ; illisible → warning loggé +
    défaut) > défaut existant : now − 30 j.
    """
    if explicit is not None:
        return explicit

    from app.models.helloasso import HelloAssoSettings, HelloAssoSyncState

    state = db.session.get(HelloAssoSyncState, 1)
    if state is not None and state.last_order_date is not None:
        return datetime.combine(state.last_order_date, time.min, tzinfo=UTC)

    settings = db.session.get(HelloAssoSettings, 1)
    if settings is not None and settings.start_date is not None:
        return datetime.combine(settings.start_date, time.min, tzinfo=UTC)

    raw = (current_app.config.get("HELLOASSO_SYNC_FROM") or "").strip()
    if raw:
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            logger.warning("HELLOASSO_SYNC_FROM illisible (%r) — défaut : now − 30 jours", raw)
        else:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

    return datetime.now(UTC) - timedelta(days=30)


def _update_sync_watermark(max_order_date: date | None) -> None:
    """Fait avancer le watermark anti-backfill après un run (MD-2/MD-3).

    ``max_order_date`` = date de commande MAX importée pendant le run
    (``None`` si aucun import → watermark inchangé). Le watermark ne recule
    jamais : un run avec fenêtre explicite plus ancienne ne doit pas le
    ramener en arrière (les dédup par ``helloasso_item_id`` couvrent le
    reste).
    """
    if max_order_date is None:
        return

    from app.models.helloasso import HelloAssoSyncState

    now = datetime.now(UTC)
    state = db.session.get(HelloAssoSyncState, 1)
    if state is None:
        state = HelloAssoSyncState(id=1)
        db.session.add(state)
    if state.last_order_date is None or max_order_date > state.last_order_date:
        state.last_order_date = max_order_date
    state.updated_at = now
    db.session.commit()


def _notify_bureau_new_members(new_members: list[tuple[User, str, str, UserRole]]) -> None:
    """Email tous les membres du bureau sur les comptes en attente créés (MD-4).

    Spec 2026-12-10-rbac-soutiens R3 : l'email indique le rôle suggéré
    (déduit des motifs au moment de la création) — le bureau valide ou
    corrige. Une seule requête bureau par run. Try/except par destinataire :
    un échec d'email ne bloque JAMAIS l'import (log + continue). Zéro bureau
    → warning loggé ; les comptes inactifs sont créés quand même.
    """
    if not new_members:
        return

    from app.services.mailer import send_new_member_pending_email

    bureau_users = db.session.scalars(db.select(User).where(User.role == UserRole.BUREAU)).all()
    if not bureau_users:
        logger.warning(
            "HelloAsso : %d nouveau(x) compte(s) en attente créé(s) — aucun membre du "
            "bureau à notifier, qualification manuelle requise",
            len(new_members),
        )
        return

    for user, member_name, member_email, role in new_members:
        for bu in bureau_users:
            if not bu.email:
                continue
            try:
                send_new_member_pending_email(
                    to_email=bu.email,
                    full_name=bu.full_name,
                    member_name=member_name,
                    member_email=member_email,
                    portal_url=url_for("members.detail", user_id=user.id, _external=True),
                    suggested_role=USER_ROLE_LABELS[role],
                )
            except Exception:
                logger.exception(
                    "Notification bureau échouée (%s ← nouveau membre %s)",
                    bu.email,
                    member_email,
                )


def _random_password() -> str:
    """Generate a cryptographically random 20-character password.

    Used when auto-creating a User from HelloAsso data.
    The user must reset their password before logging in.
    """
    alphabet = string.ascii_letters + string.digits + string.punctuation
    return "".join(secrets.choice(alphabet) for _ in range(20))


# ---------------------------------------------------------------------------
# Import des dons (spec 2026-12-11-helloasso-p3-dons)
# ---------------------------------------------------------------------------


def sync_helloasso_donations(
    client_id: str,
    client_secret: str,
    org_slug: str,
    from_date: datetime | None = None,
) -> int:
    """Fetch HelloAsso donation orders and import them as treasury Transactions.

    Import simplifié (spec 2026-12-11-helloasso-p3-dons) — même structure que
    :func:`sync_helloasso_memberships` :

      - fetch dédié ``formType=Donation`` (MD-5), items ``Processed``
        uniquement — ``Refunded``/``Cancelled`` sont skipés (MD-6) ;
      - MD-1 : 1 commande = 1 ``Transaction`` — montant = somme des centimes
        des items → euros (``Decimal``, ``Numeric(12,2)``), date =
        ``order.date.date()`` ;
      - MD-3 : donateur = payeur (``donor_first_name``/``donor_name``/
        ``donor_email``) ; pas d'adresse en API v5 → champs adresse NULL,
        ``created_by_id`` NULL (import système), ``type`` income ;
      - MD-4 : description déterministe ``Don HelloAsso — commande <id>`` ;
      - MD-2 : source ``helloasso`` — volontairement hors ``_CERFA_SOURCES``
        (les CERFA des dons HelloAsso sont générés par HelloAsso) ;
      - R3 : dédup par ``helloasso_order_id`` (commande déjà présente →
        skip), savepoint par commande — échec isolé → warning nommé
        (id commande + montant), le run continue (MD-6) ;
      - MD-7 : watermark partagé (``_update_sync_watermark``, ne recule
        jamais), départ résolu par :func:`_resolve_from_date`.

    Args:
        client_id: HelloAsso OAuth2 client ID (from ``.env``).
        client_secret: HelloAsso OAuth2 client secret (from ``.env``).
        org_slug: Organisation slug (from ``.env``).
        from_date: Lower bound for order date filtering. ``None`` → résolu
            comme pour les adhésions (MD-3/MD-7).

    Returns:
        Number of new ``Transaction`` records created in this run.
    """
    from app.models.treasury import Transaction, TransactionSource, TransactionType

    from_date = _resolve_from_date(from_date)

    client = HelloAssoClient(
        client_id,
        client_secret,
        org_slug,
        base_url=current_app.config.get("HELLOASSO_BASE_URL") or None,
    )
    created = 0
    max_order_date: date | None = None
    page = 1

    while True:
        try:
            page_data = client.get_donation_items(
                page_index=page, page_size=20, from_date=from_date
            )
        except httpx.HTTPStatusError as exc:
            logger.error("HelloAsso API error (donations, page %d): %s", page, exc)
            break
        except Exception:
            logger.exception("Unexpected error fetching HelloAsso donation page %d", page)
            break

        # MD-1 : groupement PAR COMMANDE des items Don Processed.
        orders_by_id: dict[int, list[HelloAssoItem]] = {}
        for item in page_data.data:
            if item.type != "Donation" or item.state != "Processed":
                continue
            orders_by_id.setdefault(item.order.id, []).append(item)

        for order_pk, items in orders_by_id.items():
            order_id = str(order_pk)
            amount = Decimal(sum(item.amount for item in items)) / 100
            try:
                with db.session.begin_nested():
                    # Dédup (R3) : commande déjà importée → skip.
                    existing = db.session.execute(
                        db.select(Transaction.id).filter_by(helloasso_order_id=order_id)
                    ).first()
                    if existing:
                        continue

                    payer = items[0].order.payer
                    started = items[0].order.date.date()
                    db.session.add(
                        Transaction(
                            type=TransactionType.INCOME.value,
                            amount=amount,
                            date=started,
                            description=f"Don HelloAsso — commande {order_pk}",
                            source=TransactionSource.HELLOASSO.value,
                            helloasso_order_id=order_id,
                            donor_first_name=payer.first_name,
                            donor_name=f"{payer.first_name} {payer.last_name}",
                            donor_email=payer.email,
                        )
                    )
                    # Flush déterministe DANS le savepoint : un échec ne
                    # défit que cette commande (MD-6).
                    db.session.flush()
                    created += 1
                    if max_order_date is None or started > max_order_date:
                        max_order_date = started
                    logger.info(
                        "Imported HelloAsso donation (order %s, %.2f €)",
                        order_id,
                        amount,
                    )
            except Exception:
                # MD-6 : échec isolé — warning nommé (id commande + montant),
                # le run continue avec la commande suivante.
                logger.exception(
                    "Skipping malformed HelloAsso donation (order %s, %.2f €)",
                    order_id,
                    amount,
                )

        if page >= page_data.total_pages:
            break
        page += 1

    db.session.commit()
    _update_sync_watermark(max_order_date)
    return created


# ---------------------------------------------------------------------------
# Import des billets tombola (spec 2026-12-11-helloasso-p4-tombola R4)
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class TombolaImportResult:
    """Résumé d'un import manuel (R4.7) ; ``error`` ≠ None → import avorté, 0 billet."""

    imported: int = 0
    orders_already_imported: int = 0
    skipped_items: int = 0
    error: str | None = None


def _resolve_tombola_form(client: HelloAssoClient, helloasso_url: str) -> HelloAssoForm | None:
    """Résout l'URL saisie par le bureau en formulaire (spec P4 R4.1 / MD-3).

    ``GET /forms`` paginé : correspondance exacte sur le champ ``url`` du
    ``FormLightModel`` ; repli : ``formSlug`` = dernier segment de l'URL
    collée (variante de saisie : segment seul, query absente…). Aucun
    formulaire → ``None`` : l'appelant avorte l'import (0 billet).
    """
    path = urlsplit(helloasso_url).path.rstrip("/")
    slug_fallback = path.rsplit("/", 1)[-1] if path else ""
    fallback: HelloAssoForm | None = None
    page_index = 1
    while True:
        page = client.get_forms(page_index=page_index)
        for form in page.data:
            if form.url and form.url == helloasso_url:
                return form
            if fallback is None and slug_fallback and form.form_slug == slug_fallback:
                fallback = form
        if page_index >= page.total_pages:
            return fallback
        page_index += 1


def _import_tombola_items(tombola: Tombola, items: list[HelloAssoItem]) -> TombolaImportResult:
    """Mappe les items HelloAsso en billets (R4.3–R4.5) — SANS commit.

    Un ``TombolaTicket`` par item ``Processed`` (MD-2 : pas de ``quantity``
    dans le schéma OrderItem → 1 item = 1 billet) ; ``ticket_number`` NULL
    (MD-1 : numérotation via la route ``assign`` existante). Dédup au niveau
    commande (R4.5) : une commande dont un billet porte déjà l'``order_ref``
    est entièrement skippée (re-import idempotent). L'appelant committe
    (transaction tout-ou-rien, R4.6).
    """
    orders_by_ref: dict[str, list[HelloAssoItem]] = {}
    for item in items:
        orders_by_ref.setdefault(str(item.order.id), []).append(item)

    already = set(
        db.session.scalars(
            db.select(TombolaTicket.order_ref).where(
                TombolaTicket.tombola_id == tombola.id,
                TombolaTicket.order_ref.isnot(None),
            )
        ).all()
    )

    imported = 0
    already_orders = 0
    skipped = 0
    for order_ref, order_items in orders_by_ref.items():
        if order_ref in already:
            already_orders += 1
            continue
        for item in order_items:
            # MD-4 : même filtre que la synchro adhésions (state == "Processed").
            if item.state != "Processed":
                skipped += 1
                continue
            email = _resolve_item_email(item)
            if not email:
                # Ni bénéficiaire ni payeur avec e-mail — billet impossible (R4.4).
                skipped += 1
                continue
            source = item.user or item.order.payer
            db.session.add(
                TombolaTicket(
                    tombola_id=tombola.id,
                    # Minuscules : la recherche publique normalise sa requête (routes.public).
                    email=email.lower(),
                    first_name=source.first_name,
                    last_name=source.last_name,
                    phone=None,
                    ticket_number=None,
                    order_ref=order_ref,
                )
            )
            imported += 1
    return TombolaImportResult(
        imported=imported, orders_already_imported=already_orders, skipped_items=skipped
    )


def import_tombola_helloasso(tombola: Tombola, helloasso_url: str) -> TombolaImportResult:
    """Importe manuellement les billets HelloAsso d'une tombola (spec P4 R4).

    Action explicite du bureau (R6 : aucun webhook ni polling) : résolution
    de l'URL en formulaire (``GET /forms``, R4.1), puis récupération de
    toutes les commandes du formulaire (R4.2) et import des items
    ``Processed`` (R4.3–R4.5, voir :func:`_import_tombola_items`).

    Transaction tout-ou-rien (R4.6) : un seul commit à la fin ; erreur API
    ou imprévue → rollback, 0 billet, ``error`` renseignée dans le résultat
    (l'appelant affiche le flash).

    Args:
        tombola: La tombola courante (les billets portent ``tombola_id``).
        helloasso_url: URL du formulaire telle que saisie par le bureau.

    Returns:
        :class:`TombolaImportResult` — compteurs du résumé flash (R4.7)
        ou ``error`` (import avorté).
    """
    client = HelloAssoClient(
        current_app.config.get("HELLOASSO_CLIENT_ID", ""),
        current_app.config.get("HELLOASSO_CLIENT_SECRET", ""),
        current_app.config.get("HELLOASSO_ORGANIZATION_SLUG", ""),
        base_url=current_app.config.get("HELLOASSO_BASE_URL") or None,
    )
    try:
        form = _resolve_tombola_form(client, helloasso_url)
        if form is None:
            return TombolaImportResult(
                error=(
                    "Aucun formulaire HelloAsso ne correspond à cette URL — "
                    "import avorté, 0 billet créé."
                )
            )

        items: list[HelloAssoItem] = []
        page_index = 1
        while True:
            page = client.get_form_orders(form.form_type, form.form_slug, page_index=page_index)
            items.extend(page.data)
            if page_index >= page.total_pages:
                break
            page_index += 1

        result = _import_tombola_items(tombola, items)
        db.session.commit()
        return result
    except httpx.HTTPStatusError as exc:
        db.session.rollback()
        logger.error("HelloAsso API error (tombola %s) : %s", tombola.id, exc)
        return TombolaImportResult(
            error=(
                f"Erreur API HelloAsso (HTTP {exc.response.status_code}) — "
                "import avorté, 0 billet créé."
            )
        )
    except Exception:
        db.session.rollback()
        logger.exception("Import HelloAsso tombola %s échoué", tombola.id)
        return TombolaImportResult(error="Import HelloAsso échoué — import avorté, 0 billet créé.")
