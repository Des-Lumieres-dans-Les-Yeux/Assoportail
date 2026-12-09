# Rapport — spec `2026-12-09-helloasso-integration.md` (lot P1)

Date : 2026-12-09 — Statut : P1 implémentée, commit `edf7f70` (9 fichiers,
+816/−22), revue indépendante **approve** (0 défaut bloquant).
Document vivant : à relire après toute modification du mécanisme OAuth2
HelloAsso (un durcissement rendu peut rendre faux un point ouvert ci-dessous).

## Périmètre du lot

P1 de la spec §5 (items 1-4) : authentification OAuth2 `client_credentials`
de l'API HelloAsso v5, en remplacement du portage Bearer statique
`HELLOASSO_API_TOKEN` (jamais actif — aucun flag `HELLOASSO_*` n'était lu
par `app/config.py` avant le lot).

Micro-décisions MD-1 à MD-5 (énoncées à l'envoi du run, réversibles) :
endpoint de token dérivé de `HELLOASSO_BASE_URL` (schéma + hôte +
`/oauth2/token`) ; cache `access_token` Redis TTL 25 min ; table
`helloasso_credentials` ligne unique id=1, refresh rotatif chiffré
MultiFernet, repli `client_credentials` ; flags `HELLOASSO_CLIENT_ID` /
`HELLOASSO_CLIENT_SECRET` remplaçant `HELLOASSO_API_TOKEN` partout dans le
code et `.env.example` ; skip propre sans credentials (app démarre, tâche
ne fait aucun appel).

Fichiers : `.env.example`, `PLAN.md`, `app/config.py`,
`app/models/__init__.py`, `app/models/helloasso.py` (nouveau),
`app/services/helloasso.py`, `app/tasks/helloasso_sync.py`,
`migrations/versions/0048_helloasso_credentials.py` (nouveau),
`tests/unit/test_helloasso_oauth.py` (nouveau).

Hors périmètre P1 (lots suivants) : `beat_schedule` (P2), comptes
inactifs + email au bureau (P2), colonnes Transaction `helloasso_order_id`
(P3), billets tombola (P4), webhooks (P6).

## Vérifications (assistant, indépendantes du run)

- Tests ciblés `tests/unit/test_helloasso_oauth.py` : **12 passed** (run +
  relance assistante, httpx 100 % mocké à la frontière HTTP, Redis réel de
  test 56380, purge `helloasso:*`).
- Suite complète : **690 passed, 2 skipped in 342 s** (run + relance
  assistante, `exit 0`).
- ruff : **0.9.0** (pin CI, `./.testenv`) check + format clean ; aussi
  clean sous 0.17.3 (PATH) — dérive de version écartée.
- `flask db heads` : tête unique `0048`.
- **Probe migration sur base neuve** (`assoportail_p1probe`, créée à vol) :
  chaîne `0001→0048` rc=0 ; table `helloasso_credentials` avec les 4 colonnes
  attendues (`id` integer PK, `refresh_token_encrypted` text NOT NULL,
  `refresh_expires_at` / `updated_at` timestamptz NOT NULL) ;
  `alembic_version = 0048`. Base jetable laissée sur le serveur de test
  (127.0.0.1:55440) — nettoyage `dropdb` en attente d'accord utilisateur.
- Scan exfiltration du diff complet (992 lignes) : **0 commande sortante**.

## Revue indépendante (2026-12-09)

Revue par sous-agent isolé sur le diff complet (fichier, pas de collage),
confrontée aux patterns de référence (`app/services/gmail.py:34`,
`app/models/email.py:201`). Verdict : **approve — aucun défaut bloquant
introduit par le lot**. Rapport détaillé d'origine :
`~/.hermes/cache/scratch/asso-p1-review-findings.md` (hors dépôt).

### Commentaires de la revue — 10 points non bloquants

1. `access_token` mis en cache **en clair** dans Redis (mandat MD-2, jeton
   court-vie 30 min, Redis interne) — envisager une clé/DB Redis dédiée ou
   du chiffrement si l'exigence monte. [introduit par le lot]
2. Pas de **verrou distribué** sur la rotation concurrente du
   `refresh_token` entre workers gunicorn/celery ; le repli
   `client_credentials` borne le dommage au pire à un appel rate-limité de
   trop (`invalid_grant` → repli), pas de corruption d'état. [introduit
   par le lot]
3. **TTL de cache figé** à 25 min au lieu d'être dérivé du `expires_in`
   renvoyé par l'API (si la durée réelle passait sous 25 min, risque de 401
   jusqu'à expiration du cache). [introduit par le lot]
4. `HELLOASSO_BASE_URL` **non validé** : pas d'allowlist d'hôtes
   (`*.helloasso.com` / `*.helloasso-sandbox.com`) ni de contrôle de
   schéma — entrée de confiance opérateur, mais défense en profondeur bon
   marché ; `token_url` écarte aussi tout path au-delà de l'hôte
   (contractuel MD-1). [introduit par le lot]
5. `_persist_refresh_token` appelle `db.session.commit()` **en cours de
   sync** : un refresh déclenché en page N>1 commiterait anticipément les
   insertions Membership de la page précédente (théorique ; le commit
   final reste en fin de fonction). [introduit par le lot]
6. `response.json()` et `data["access_token"]` ne sont pas des
   `httpx.HTTPError` : une réponse 2xx malformée propagerait hors du
   garde-fou de repli du refresh. [introduit par le lot]
7. `redis.from_url()` recréé à chaque appel sans fermeture — réplique du
   pattern préexistant du repo (`app/blueprints/auth/routes.py:53`,
   `app/tasks/email_rules.py:248`). [préexistant]
8. Migration 0048 sans contrainte `CHECK (id=1)` sur la ligne unique —
   cohérent avec le pattern préexistant `google_app_credentials` /
   `gmail_tokens`. [préexistant]
9. `PLAN.md` documentait encore `HELLOASSO_API_TOKEN` (lignes 504, 757) —
   **corrigé dans le lot** (commit `edf7f70` : bloc OAuth2 + section 7).
   [préexistant]
10. Création auto d'un User `is_active=True` à mot de passe aléatoire dans
    le corps de `sync_helloasso_memberships` — remplacée en P2 selon spec
    §5 (compte inactif + email au bureau). [préexistant]

### Évaluation des 4 déviations déclarées par le run (toutes justifiées)

1. Signature de `sync_helloasso_memberships` `(api_token, org_slug)` →
   `(client_id, client_secret, org_slug)` : MD-4 impose le rename partout ;
   l'ancien port n'était pas fonctionnel ; appelant unique mis à jour.
2. `app/models/__init__.py` touché : enregistrement obligatoire du modèle
   pour Alembic (sinon la migration 0048 porterait sur une table inconnue
   de l'ORM).
3. Stamp alembic périmé réparé sur la base de test : infrastructure de
   test, hors code applicatif.
4. `setex` → `set(ex=)` : sémantiquement équivalent (TTL atomique),
   corrige une dépréciation redis-py 8.x.

### Backlog P2 (points à greffer, par ordre de coût)

- #6 : `response.json()` / `KeyError` dans le garde `httpx.HTTPError`.
- #3 : TTL de cache dérivé du `expires_in` réel (plafonné sous l'expiration).
- #4 : allowlist d'hôtes sur `HELLOASSO_BASE_URL` (schéma https +
  `*.helloasso.com` / `*.helloasso-sandbox.com`).
- #2 : lock Redis (SETNX) autour de l'échange si la concurrence monte.
- #1 : clé/DB Redis dédiée ou chiffrement du cache si l'exigence monte.
- Piège conftest (remonté par le run) : la suite laisse `alembic_version`
  après `drop_all` — ajouter `DROP TABLE alembic_version` dans `clean_db`.

## Notes d'exploitation

- `.env` prod (VM DOCKER) et staging : prévoir
  `HELLOASSO_CLIENT_ID` / `HELLOASSO_CLIENT_SECRET` (+ conserver
  `HELLOASSO_ORGANIZATION_SLUG`) ; l'ancien `HELLOASSO_API_TOKEN` devient
  mort. Valeurs créées côté HelloAsso — jamais lues ni affichées par
  l'assistant. Aucune URL de callback n'est requise : le flux
  `client_credentials` + `refresh_token` est server-to-server ; le grant
  `authorization_code` (qui utiliserait un redirect URI) est réservé aux
  partenaires (doc officielle dev.helloasso.com, vérifié 2026-12-09).
- D4 (spec §8) : validation live en sandbox vs prod en lecture seule — non
  tranchée, non bloquante (P1 100 % mocké).
- Mise en service : rebuild app/worker/beat sur la VM, migrations auto au
  démarrage ; la synchro périodique n'est active qu'à partir de P2
  (`beat_schedule`).
