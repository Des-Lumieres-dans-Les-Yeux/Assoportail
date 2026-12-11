# Intégration HelloAsso — proposition

Statut : **approuvée (2026-12-09) avec modifications user** — décisions consignées en §8. Modifications : P3 simplifié (pas de CERFA pour les dons importés), P2 = compte en attente + email au bureau (pas de création auto de comptes actifs), pas de backfill, P4 import des billets validé, staging sur serv-ics-testing.
Sources : code Assoportail vérifié le 2026-12-09 + documentation officielle HelloAsso API v5 (dev.helloasso.com, consultée le 2026-12-09).

## 1. Intent

Centraliser dans le portail tout ce qui se recoupe avec HelloAsso :
- **Récupérer** : dons, tombola (billetterie), adhésions — « tout ce qu'on peut », **sans backfill** (à partir de la mise en service).
- **Pointer** : lien vers la campagne d'adhésion (les membres arrivent sur HelloAsso à leur renouvellement), lien vers la billetterie de la tombola dans l'onglet tombola.
- **CERFA** : HelloAsso génère déjà les siens pour ses dons. Le portail garde les CERFA **uniquement pour les dons saisis à la main** ; les dons importés de HelloAsso en sont exclus.

## 2. État actuel vérifié (2026-12-09)

### 2.1 L'intégration existante est dormante et non fonctionnelle en l'état
- `app/services/helloasso.py` : le client envoie `HELLOASSO_API_TOKEN` en **Bearer statique** contre `api.helloasso.com/v5`. L'API v5 exige **OAuth2** (`grant_type=client_credentials`, clientId + clientSecret → `access_token` JWT 30 min + `refresh_token` rotatif 1 mois). Un token statique ne peut pas fonctionner — les noms de flags `.env` actuels reflètent cette interface supposée (PLAN.md : « Members API | HelloAsso API | REST, token in .env »).
- `app/config.py` : **aucune variable `HELLOASSO_*` n'y est lue** (grep vérifié : 0 occurrence) → même présente dans `.env`, `current_app.config.get("HELLOASSO_API_TOKEN", "")` renvoie `""` en permanence.
- `app/tasks/helloasso_sync.py` (`tasks.sync_helloasso`) : existe, skip proprement si credentials manquants, mais **n'est pas déclaré dans `beat_schedule`** → jamais déclenché automatiquement. Son docstring dit « Scheduled via Celery beat » — ce n'est pas le cas.
- `.env.example` documente `HELLOASSO_API_TOKEN` (ligne 44) — à mettre à jour en P1.
- Prod : `~/DLDLY-portal/.env` contient `HELLOASSO_API_TOKEN` + `HELLOASSO_ORGANIZATION_SLUG` (noms vérifiés sans lire les valeurs), conteneurs non recréés → variables non chargées. **Aucun risque prod aujourd'hui (double dormance config + beat), mais rien ne fonctionne non plus.**

### 2.2 Mécaniques du portail déjà en place (réutilisables)
- `Membership` (source helloasso/cash, `helloasso_order_id` unique, `is_pending`, expiration 365 j) + logique de sync : dédup par n° de commande, savepoints par item, **rattachement des utilisateurs par email** (`item.user.email` ou `order.payer.email`, en minuscules — vérifié helloasso.py:244-248). Actuellement : création auto d'un `User` `is_active=True` avec mot de passe aléatoire (helloasso.py:250-264) — **comportement à remplacer** (décision user, §8).
- `Transaction` (trésorerie) : `source=DONATION` (colonne `String(20)`, pas d'enum en base — ajout d'une valeur = changement de code uniquement), champs donateur (prénom, nom, adresse, code postal, ville, email), `donor_payment_mode`, et machinerie CERFA (`cerfa_number` DON-AAAA-NNNNN séquentiel unique, génération, envoi, Drive) — **la machinerie CERFA reste réservée aux dons manuels** (décision user).
- `Tombola` + `TombolaTicket` : billet avec `order_ref` (String(100) nullable — déjà conçu pour une référence de commande externe), `ticket_number` nullable, tirage au sort (`winner_ticket_id`), anonymisation ; import CSV/XLSX existant (`upload.py`).
- `check_membership_expiry` (quotidien, celery) : emails de rappel à J-30 et J-7 — point d'accroche pour le lien de renouvellement. Mécanique d'emails existante (seed-admin, activation, rappels) réutilisable pour la notification bureau.
- `association_config` (modèle key-value) + précédent d'OAuth chiffré : `google_app_credentials` + MultiFernet (PLAN.md « OAuth encryption | cryptography (MultiFernet) »).

## 3. API HelloAsso v5 — faits clés (docs officielles)

- **Authentification** : OAuth2 `grant_type=client_credentials` avec `client_id` + `client_secret` (client créé dans l'administration HelloAsso de l'asso ; privilèges association : `AccessPublicData`, `AccessTransactions`, `Checkout`). `POST https://api.helloasso.com/oauth2/token` → `access_token` (JWT, `expires_in` 1800 s = 30 min) + `refresh_token` (1 mois, **rotatif** : chaque refresh renvoie un nouveau refresh_token ; docs : utiliser le refresh_token, ne pas se ré-authentifier avec les credentials). L'endpoint d'authentification est **rate-limité** (page docs dédiée) → cache de token obligatoire.
- **Environnements** : prod `https://api.helloasso.com/v5` ; **sandbox** `https://api.helloasso-sandbox.com/v5` (asso de test, cartes virtuelles) → développer sans argent réel.
- **Endpoints utiles** (rôles OrganizationAdmin/FormAdmin obtenus par l'association via son client) :
  - `GET /organizations/{slug}/orders` — commandes de l'organisation (filtres : type de formulaire, dates).
  - `GET /organizations/{slug}/forms/{formType}/{formSlug}/orders` (+ `.../items`, `.../payments`, `.../stats`) — par formulaire.
  - `GET /organizations/{slug}/forms` (liste, filtres type/état) et `GET /organizations/{slug}/formtypes` — découverte des formulaires existants (Adhésion, Don, Événement…).
  - `GET /payments/{id}` ; `POST /payments/{id}/refund` (remboursements).
  - `GET /organizations/{slug}/cash-out/{cashOutId}/export` — versements (hors périmètre v1).
  - Checkout : `POST /organizations/{slug}/checkout-intents` → `redirectUrl` (paiement dans le portail — **hors périmètre v1**).
- **Webhooks** (notifications Order/Payment : paiement autorisé don/checkout, commande créée, remboursé, contesté, échéance refusée/annulée, éligibilité…) + vérification d'authenticité documentée → alternative temps réel au polling (option phase ultérieure ; la v1 en polling n'a besoin d'aucun endpoint entrant).
- **Valeurs à vérifier à l'implémentation (sandbox/swagger), pas supposer** : enum exact `formType` (adhésion/don/événement), schéma complet du payer, format des URLs publiques des formulaires.

## 4. Approches

- **A — Polling périodique (Celery beat)** : prolonge le mécanisme existant (`tasks.sync_helloasso` + beat). Simple, aucune surface publique nouvelle, latence 15-30 min suffisante pour dons/adhésions/tombola. **Retenu pour la v1** (validation user).
- **B — Webhooks** : temps réel, mais endpoint public + vérification de signature + gestion des rejeux. Option ultérieure.
- **C — Checkout (encaissement dans le portail)** : hors périmètre — la demande est de pointer vers HelloAsso.

## 5. Proposition par phases

### P1 — API : authentification et flags (fondation)
1. Flags `.env` selon la réalité : `HELLOASSO_CLIENT_ID`, `HELLOASSO_CLIENT_SECRET`, `HELLOASSO_ORGANIZATION_SLUG` (conservé — vrai concept HelloAsso), + `HELLOASSO_BASE_URL` optionnel (défaut prod ; sandbox pour les tests). `.env.example` mis à jour ; l'ancien `HELLOASSO_API_TOKEN` est supprimé/renommé — aujourd'hui aucun flag CLIENT_ID/CLIENT_SECRET n'existe : les deux valeurs créées dans HelloAsso devront être placées dans les nouveaux champs (prod et staging).
2. Câblage `app/config.py` (pattern `os.environ.get`, défaut `""`).
3. Client OAuth2 dans `app/services/helloasso.py` : échange client_credentials ; cache de l'`access_token` (mémoire/Redis, refresh avant expiration ~25 min) ; **`refresh_token` rotatif persisté chiffré** (table `helloasso_credentials`, migration, pattern MultiFernet de `google_app_credentials`) ; repli sur client_credentials si refresh invalide ; Bearer injecté par requête.
4. Tests unitaires httpx mockés (aucun appel réel). Validation live uniquement en staging/sandbox, après accord.

### P2 — Adhésions (synchro par email + notification bureau)
- **Synchro par email** (réponse à la question user : oui, c'est déjà le mécanisme du code) : rattachement au portail par **email** du bénéficiaire/payer ; dédup des adhésions par n° de commande HelloAsso (`helloasso_order_id`, unique).
- **Nouveau membre inconnu du portail (décision user)** : remplacer la création auto de compte actif (mot de passe aléatoire, `is_active=True`) par : compte **inactif en attente** (nécessaire au FK `Membership.user_id`) + **email au bureau** (« nouveau membre à qualifier ») avec lien vers la fiche ; le bureau définit les droits d'accès (rôle, activation). Réutiliser la mécanique d'emails existante.
- Sync corrigée par P1 (auth) ; `tasks.sync_helloasso` ajouté à `beat_schedule` (toutes les 30 min proposé).
- **Pas de backfill (décision user)** : premier run avec `from` = date de mise en service ; ensuite incrémental (watermark = dernière date importée).
- Règles conservées : items `type=Membership` + état `Processed`, expiration = date de commande + 365 j (règle portail).

### P3 — Dons (simplifié — décision user)
- **Pas de CERFA côté import** : HelloAsso génère déjà les CERFA de ses dons. Les dons importés **n'entrent jamais dans le flux CERFA** du portail ; les CERFA du portail restent réservés aux dons saisis à la main.
- Import des commandes de type Don (état `Processed`) → `Transaction` : montant (centimes → euros), date, description, donateur mappé depuis payer/bénéficiaire (champs existants).
- **Marquage explicite** des dons importés pour les exclure du CERFA et les distinguer dans la trésorerie : nouvelle valeur de source (`HELLOASSO`) + colonne `helloasso_order_id` (String(100), unique, nullable, indexé) pour la dédup — migration. Le builder vérifie que la liste trésorerie, la génération CERFA et les exports excluent bien les dons importés du flux CERFA.
- Remboursements (état `Refunded`) : skip au polling (décision par défaut ; le builder signale si un traitement différent s'impose).

### P4 — Tombola (lien + import des billets — validé)
- **Lien** : colonne `tombolas.helloasso_url` (nullable) → bouton « Billetterie HelloAsso » dans l'onglet tombola. Formulaire découvert via l'API (`GET /forms`) ou URL saisie par le bureau.
- **Import des billets (validé)** : commandes/items du formulaire tombola → `TombolaTicket` (email, nom, `order_ref` = référence HelloAsso pour dédup) ; rattachement à la `Tombola` du portail via l'URL/slug du formulaire stocké. `ticket_number` : null ou numérotation à l'import — à trancher à l'implémentation (les billets importés doivent être tirables au sort).
- Pas de backfill : même principe incrémental que P2.

### P5 — Renouvellement d'adhésion (pointage)
- URL de la campagne d'adhésion : saisie en `association_config` (bureau) ou découverte auto via l'API (formulaire Membership publié).
- Bouton « Renouveler mon adhésion » : page membre + lien dans les emails de rappel J-30/J-7 (`check_membership_expiry`).
- **Maquette d'abord** (règle frontend-mockup-confirm), puis code.

### P6 — Options ultérieures (hors v1)
- Webhooks (temps réel), rapprochement des versements (cash-out), Checkout dans le portail, remboursement via webhook.

## 6. Non-objectifs (v1)
- Pas d'encaissement dans le portail (Checkout). Pas de CERFA pour les dons importés. Pas de backfill historique. Pas d'API Plus Billetterie, pas de crowdfunding. Aucun test avec argent réel sans accord explicite.

## 7. Staging — serv-ics-testing + portail-dev.benetnath.fr (demandé)
- Machine : **serv-ics-testing** (= la machine de cet agent, vérifié : hostname, Tailscale 100.89.213.10) — ressources vérifiées 2026-12-09 : 46 Go RAM libre, 163 Go disque libre, docker opérationnel.
- Stack staging dédiée : projet compose séparé (`assoportail-staging`, fichiers dans `~/Assoportail-staging/`, build depuis le repo local), ports non conflictuels (app **8126** ; tests existants : 55440/56380 ; preclinilab : 8000/5432/6379 ; diggypaper : 8123). Migrations + seed-admin au démarrage (entrypoint existant). Identifiants admin générés, dans `~/Assoportail-staging/.env` (600), jamais affichés.
- **URL publique `portail-dev.benetnath.fr` : EN LIGNE (2026-12-09)**. Exposition via **NPM sur la VM DOCKER** (même approche que `code.benetnath.fr`) : proxy host **#27** → `http://100.89.213.10:8126` (IP Tailscale de serv-ics-testing), certificat Let's Encrypt **#28** (expire 09/03/2027), Force SSL, Cache Assets/Block Exploits/Websockets on, HTTP/2 off. **Aucun Cloudflare Tunnel nécessaire** (NPM et serv-ics-testing se joignent en Tailscale). Le 525 diagnostiqué plus tôt venait de l'**absence de bloc serveur NPM** pour ce nom — la zone CF a un **DNS wildcard** (`*.benetnath.fr`), donc tout sous-domaine résout vers l'edge Cloudflare ; sans proxy host NPM, le handshake échoue (525). Verrou : `https://portail-dev.benetnath.fr` → 302 vers login, en-têtes app (CSP, HSTS).
- Notes annexes (constat 2026-12-09) : `2fa.benetnath.fr` sain (proxy host depuis le 08/12) ; `2fauth.benetnath.fr` n'a **jamais** eu de proxy host (record absent — résolu uniquement par le wildcard, 525 cosmétique, rien à supprimer) ; `www.benetnath.fr` proxy host #10 Offline (port éphémère docker mort de juin), non modifié.
- Stack staging opérationnelle : app **healthy**, worker celery ready, beat up, db/redis healthy ; migrations 0001→0008 ; admin seedé `admin@portail-dev.benetnath.fr` (rôle bureau, actif). Accès : `https://portail-dev.benetnath.fr` (public) ou `http://serv-ics-testing:8126` / `http://100.89.213.10:8126` (Tailscale/LAN ; `/health` et `/api/docs` réservés aux IP privées par l'app — 403 depuis l'extérieur, normal).
- Le staging a servi à valider le fix d'affichage convention signée (`985c9b7`) : **poussé** le 2026-12-09 (CI/harness/Deploy verts) et **déployé en prod** le même jour (VM DOCKER `~/DLDLY-portal`, rebuild app/worker/beat, marqueur vérifié en conteneur, données contrôlées : 22 users / 23 memberships / 9 transactions / 23 centers).

## 8. Décisions user (2026-12-09, consignées)
- **D1 Périmètre** : « ok pour tout » P1→P5, P3 simplifié.
- **CERFA** : « les CERFA sont déjà générés par helloasso, pas besoin de reprendre cela. on génère les CERFA uniquement pour les dons saisis dans le portail, car ils ne viennent pas de helloasso. »
- **Adhésions** : « pour l'adhésion, on synchro par l'email ? » → oui (mécanisme existant, §5 P2). « si un membre adhère mais n'existe pas dans le portail, le bureau doit recevoir un mail pour définir les droits d'accès de ce nouveau membre. »
- **D3 Backfill** : « pas de backfill. »
- **D2 Tombola** : « D2, import ».
- **Staging** : « tu peux faire un staging dans serv-ics-testing ? avec un portail-dev.benetnath.fr ? » → §7.
- **D4 Environnement de test live** : sandbox HelloAsso vs prod lecture seule — à trancher quand le staging sera prêt (recommandation : sandbox d'abord).