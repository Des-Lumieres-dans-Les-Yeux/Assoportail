# Spec : LinkedIn — choisir la page administrée lors de la connexion OAuth

Date : 2026-12-08 — Statut : validée (contrat utilisateur)

## Contexte

`linkedin_oauth_callback` prend `elements[0]["organization"]` de
`organizationAcls` silencieusement et l'enregistre comme LE compte LinkedIn.
Un compte qui administre plusieurs pages n'a aucun choix — la mauvaise page
peut être verrouillée. Le flux Facebook (`fb_oauth_callback` → `fb_select_page`)
possède déjà le motif exact : stash session → page de choix → POST validé.
On reproduit ce motif pour LinkedIn.

## Périmètre

1. §1 — Récupération de TOUTES les orgs administrées (+ warning pagination).
2. §2 — Exactement 1 org : flux inchangé (sauvegarde directe).
3. §3 — 0 org : flash existant inchangé.
4. §4 — ≥2 orgs : page de choix (noms réels, jetons jamais en HTML/URL).
5. §5 — POST du choix : validation contre le stash, 400 sinon, sauvegarde.
6. §6 — Flash de confirmation inchangé.

Ne couvre PAS (voir « Hors périmètre ») : multi-page simultanée, pagination
réelle au-delà de la première page, scopes OAuth, flux Facebook.

## §1 Récupérer toutes les orgs administrées

Après l'échange de token, appel `organizationAcls` (q=roleAssignee,
role=ADMINISTRATOR, state=APPROVED — params inchangés). Tous les `elements`
sont exploités (plus seulement `elements[0]`). Chaque URN
`urn:li:organization:<id>` est ramenée à `<id>`.

Pagination : si `paging.total > 50`, la première page seule est traitée et un
log WARNING est émis (comptes d'orgs, jamais de jeton ni de secret).

## §2 Exactly 1 org — flux inchangé

Sauvegarde directe via `_save_linkedin_account` (upsert existant sur
platform `linkedin` — COMPORTEMENT INCHANGÉ : une seule page LinkedIn
connectée à la fois ; reconnexion = bascule de page). Aucune page
intermédiaire : les petits comptes ne voient aucune différence.

## §3 0 org — flash existant inchangé

Même flash « Aucune page LinkedIn administrée par ce compte. … » (danger) +
redirect `list_accounts`. Aucun compte créé.

## §4 ≥2 orgs — page de choix

- Nouvelle route GET `/social/accounts/linkedin/select-page`
  (`@bureau_required`), template dédié.
- Chaque org listée par son nom réel : `GET /rest/organizations/{id}` →
  `localizedName` ; fallback « Organisation {id} » si fetch KO.
- Chaque ligne = bouton/radio + submit unique (form POST avec `org_id`).
- Jetons : JAMAIS dans le HTML ni les URLs. Stockés temporairement en
  `session` sous clé dédiée (`linkedin_pending_account`), pop à l'usage,
  TTL implicite de session. Seuls `id` + `name` passent au template.
- Aucune écriture en base avant le choix (table vide au GET).
- Session expirée au GET (stash absent) : flash warning + redirect
  `list_accounts` (motif existant `fb_select_page`).

## §5 POST du choix

- `org_id` du form vérifié contre la liste du stash session ; absent du
  stash (ou stash popé/expiré) → **400**, sans écriture.
- Sinon : pop du stash, puis `_save_linkedin_account(org_id, token, …)`
  (upsert existant — comportement inchangé, cf. §2).
- Multi-page simultanée = lot futur distinct (documenté, hors périmètre).

## §6 Flash de confirmation inchangé

`_save_linkedin_account` continue de flasher
« Page LinkedIn « NOM » connectée. » (success) — inchangé.

## Scopes

Déjà demandés au start OAuth : `w_organization_social` +
`r_organization_social` + `rw_organization_admin`. Rien à changer côté
creds utilisateur.

## Tests

Fichier `tests/unit/test_social_linkedin.py` — httpx mocké à la frontière
HTTP (fixture monkeypatchant `httpx.post`/`httpx.get`), fixtures client du
conftest global (`bureau_client`), assertions DB via `app.app_context()`.

- §2 : 1 org → save direct, redirect `list_accounts`, aucune page intermédiaire.
- §3 : 0 org → message d'erreur actuel, aucune écriture.
- §4 : GET choix affiche LES DEUX noms réels ; table vide au GET ; jeton
  absent du HTML et des URLs.
- §4 : fetch nom KO pour une org → fallback « Organisation {id} ».
- §5 : POST org non présentée → 400 sans écriture.
- §5 : POST valide → creds contiennent l'`organization_id` choisi +
  `display_name` = nom réel ; stash popé (second POST → 400).
- §6 : flash « Page LinkedIn « NOM » connectée. » présent après POST valide.
- §1 : `paging.total > 50` → warning loggé (sans jeton), première page traitée.

TDD : tests rouges avant implémentation. Suite complète relancée en fin de run.

## Hors périmètre (noté, non tranché)

- Multi-page LinkedIn simultanée (plusieurs comptes connectés en même temps)
  — lot futur distinct ; l'upsert par platform reste unique.
- Pagination réelle `organizationAcls` au-delà de 50 orgs (seul un warning
  est émis ; le fetch des pages suivantes n'est pas implémenté).
- Le stash vit dans le cookie de session SIGNÉ (non chiffré) — même
  exposition que le motif Facebook existant `fb_pages` ; choice assumé par
  le contrat (« TTL implicite de session »).