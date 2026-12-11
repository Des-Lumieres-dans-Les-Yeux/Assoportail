# Lot RBAC — rôle « Membre soutien » avec compte et accès restreint

Date : 2026-12-10
Statut : proposition (arbitrages utilisateur du 2026-12-10 : 1a 2a 3a 4a)
Base : `ed6a659` (hotfix synchro HelloAsso) — ce lot s'y greffe et remplace
la branche « soutien sans compte » (table `helloasso_supporters`).

## 1. Contexte et arbitrages

Constats vérifiés dans le code (2026-12-10) :

- `UserRole` (`app/models/user.py:48-52`) : enum PG natif `user_role`,
  valeurs `member` / `bureau`. Décorateurs existants : `bureau_required`,
  `permission_required`, `any_permission_required`, `member_required`
  (`app/decorators.py`) — ce dernier n'est utilisé nulle part.
- Permissions granulaires existantes (`app/models/user.py:23-45`) : 12
  valeurs `UserPermission`, `BUREAU_DEFAULT_PERMISSIONS` = tout,
  `MEMBER_DEFAULT_PERMISSIONS` = tout sauf `treasury`/`members`/`mailing`.
  `has_permission` (`:251`) : bureau → tout ; membre → liste explicite.
- Accès effectif des blueprints : `bureau_required` + permissions
  granulaires + `login_required` brut (dashboard `/`,
  `/members/profile`, `/members/profile/edit`, auth). `member_required`
  non utilisé.
- `/members/profile` (`app/blueprints/members/routes.py:963-982`,
  `@login_required`) affiche déjà les adhésions de l'utilisateur courant
  + participations + heures bénévoles → « sa propre adhésion » couvert.
- Dashboard (`app/blueprints/dashboard/routes.py:16-24`,
  `@login_required`) : KPI + 5 prochains événements pour tout connecté ;
  sections bureau déjà restreintes.
- `MemberCreateForm` / `MemberEditForm` ont déjà les champs `role`
  (`_ROLE_CHOICES` généré depuis l'enum, `forms.py:20`) et `permissions`
  (MultiCheckbox, défaut `MEMBER_DEFAULT_PERMISSIONS`, `forms.py:71-75`).
- Page Soutiens actuelle (`list_soutiens`, `routes.py:846-857`) : liste
  `HelloAssoSupporter` (table importée SANS compte, choix P2b « 1b »).
- Prod : `helloasso_supporters` = 0 ligne (synchro jamais aboutie avant
  le hotfix) → aucune donnée à migrer, la table peut être supprimée.

Arbitrages utilisateur (2026-12-10, réponses « 1a 2a 3a 4a ») :

1. **1a** — le hotfix `ed6a659` est poussé/déployé tel quel ; ce lot
   remplace ensuite le chemin soutien.
2. **2a** — périmètre soutien minimal : tableau de bord + sa propre
   adhésion + annonces du bureau ; tout le reste refusé.
3. **3a** — rôle assigné automatiquement par la synchro (item « soutien »
   → rôle soutien ; formulaire actif → rôle actif), compte en attente +
   notification bureau ; le bureau peut corriger le rôle.
4. **4a** — table `helloasso_supporters` supprimée ; la page « Soutiens »
   devient la liste des users à rôle soutien.

## 2. Règles

Décisions utilisateur 2026-12-10 : « 1a 2a 3a 4a », puis « une
qualification manuelle avec nom prénom… fais un petit panel » (R7),
puis « parfait » sur la spec et les maquettes → **option a retenue
pour R6** (pas de module annonces dans ce lot) et feu vert au run.


### R1 — Enum et permissions par défaut

- `UserRole.SOUTIEN = "soutien"` (migration 0052 :
  `ALTER TYPE user_role ADD VALUE IF NOT EXISTS 'soutien'` dans un
  `autocommit_block` alembic — PG interdit l'usage de la nouvelle valeur
  dans la même transaction).
- `SOUTIEN_DEFAULT_PERMISSIONS: frozenset[str] = frozenset()` — aucun
  droit granulaire : tous les routes `permission_required` /
  `any_permission_required` refusent le soutien automatiquement (bureau
  contournant inchangé).
- Propriété `is_soutien` sur `User` (miroir de `is_bureau`, `user.py:249`).
- `_ROLE_CHOICES` se met à jour tout seul (généré depuis l'enum) —
  libellés français à prévoir pour les trois rôles
  (« Bureau », « Membre actif », « Membre soutien ») via un mapping
  explicite dans `forms.py` (les `.capitalize()` actuels produisent
  « Member »/« Bureau »/« Soutien »).

### R2 — Validation des formulaires membre

- Rôle `soutien` → la liste `permissions` est forçée vide à la soumission
  (règle serveur, pas seulement UI) ; un rôle non-soutien conserve le
  comportement actuel.
- Le bureau peut changer le rôle d'un compte existant (formulaire déjà
  en place) — dont activer un compte en attente en assignant/corrigeant
  le rôle (flux « notification bureau → assignation » du process
  utilisateur).

### R3 — Synchro : un seul chemin, rôle déduit

- La branche « soutien sans compte » du hotfix est **remplacée** : tout
  item `Membership`/`Processed` (actif ou soutien) crée/monte un compte
  `User` + une `Membership` (source `HELLOASSO`, `helloasso_item_id` =
  clé de dédup R5 du hotfix, `helloasso_order_id` informatif).
- Rôle déduit de `_is_supporter_item` (motifs `supporter_patterns` des
  réglages HelloAsso — conservés, `HelloAssoSettings` inchangé) :
  soutien → `UserRole.SOUTIEN` + `SOUTIEN_DEFAULT_PERMISSIONS` ;
  sinon → `UserRole.MEMBER` + `MEMBER_DEFAULT_PERMISSIONS`.
- Compte créé `is_active=False` (en attente) + le membre du bureau
  reçoit la notification existante (`_notify_bureau_new_members`),
  enrichie du rôle suggéré. La notification ne vise que les
  **comptes nouvellement créés** — conforme à la règle utilisateur
  « notification du bureau si membre non présent dans le portail ».
- Email du payeur déjà présent dans le portail → l'adhésion est montée
  sur le compte existant et **le rôle n'est pas modifié** par la synchro
  (le bureau qualifie). Cas réel observé prod 2026-12-10 après
  déploiement du hotfix `ed6a659` : 3/3 adhésions importées montées sur
  des comptes existants (doublons/renouvellements possibles —
  qualification bureau, jamais de fusion automatique).
- Résolution d'email (R1/R2 du hotfix) et garde « commande ambiguë »
  (R4 du hotfix : ≥ 2 items adhérents d'une même commande sans email
  distinguable → skip total + warning) s'appliquent désormais
  indifféremment aux items actifs et soutien — un seul chemin, une
  seule dédup par item.
- `Membership.is_pending` : inchangé (confirmation de paiement
  HelloAsso), distinct de `User.is_active` (validation bureau).

### R4 — Page Soutiens (4a)

- `list_soutiens` requête `User.role == SOUTIEN` (ordre desc par
  création) + leurs adhésions ; le template `soutiens.html` est
  réécrit (liste users : nom, email, rôle d'adhésion déduit des
  adhésions, statut du compte) — **maquette obligatoire**
  (skill frontend-mockup-confirm) avant implémentation.
- Modèle `HelloAssoSupporter` (`app/models/helloasso.py`) supprimé,
  avec ses imports/tests ; la navigation « Soutiens » est conservée
  (accès bureau, comme aujourd'hui).

### R5 — Suppression de la table (migration 0052)

- `DROP TABLE helloasso_supporters` (0 ligne en prod au moment du lot ;
  `downgrade()` recrée la table vide + index — symétrique).
- `HelloAssoSyncState`, `HelloAssoCredentials`, `HelloAssoSettings`
  inchangés (la synchro continue d'utiliser watermark + patterns).

### R6 — « Annonces du bureau » : point ouvert

Aucune fonctionnalité « annonces » n'existe aujourd'hui dans le portail
(vérifié : aucun template/route ; le dashboard affiche KPI + 5 prochains
événements pour tout connecté). Le périmètre 2a inclut « annonces du
bureau » pour le soutien. Deux options :

- **a (retenue — décision utilisateur « parfait » 2026-12-10)** : pas
  de développement — le flux d'information du soutien = dashboard
  (événements à venir) + adhésion propre. À révaluer quand le besoin
  se précisera.
- **b (mini-lot séparé)** : module « annonces » minimal (posté par le
  bureau, lecture soutien/membres) — modèle + migration + UI + maquettes,
  hors périmètre de ce lot.

### R7 — Panel « Qualification HelloAsso » (qualification manuelle)

Contexte : la synchro skippe les items non importables (commandes
ambiguës R4 du hotfix, items malformés) sans les persister — le bureau
doit aujourd'hui les ressaisir à la main. Décision utilisateur
2026-12-10 : « une qualification manuelle avec nom prénom pour assigner
à un user existant ou créer un nouveau membre serait le plus simple.
fais un petit panel pour cela. »

- Persistance : nouvelle table `helloasso_pending_items` (migration
  0053) — `helloasso_item_id` unique, `order_id`, `first_name`,
  `last_name`, `amount`, `order_date`, `item_name`, `reason`
  (`ambiguous_order` | `malformed`), `status` (`pending` | `qualified` |
  `dismissed`), `created_at`. La synchro enregistre les items skippés
  au lieu de ne loguer que des warnings ; la dédup par
  `helloasso_item_id` (R5 hotfix) reste la clé unique d'import.
- Page « Qualification HelloAsso » (blueprint members, `bureau_required`)
  : liste des items `pending` (prénom, nom, montant, date commande,
  n° commande, produit, raison) + qualification par item (maquette 04) :
  - **Assigner à un membre existant** : recherche par nom/prénom/email →
    sélection du compte → création d'une `Membership` (source HELLOASSO,
    `helloasso_item_id`, `helloasso_order_id`, montant, dates) montée sur
    ce compte ; le rôle n'est PAS modifié (le bureau qualifie).
  - **Créer un nouveau membre** : prénom/nom préremplis depuis l'item,
    email saisi par le bureau (l'email du bénéficiaire est inconnu),
    rôle suggéré selon l'item (soutien → `soutien`, sinon `member`),
    `is_active` au choix du bureau (décoché = compte en attente +
    mot de passe aléatoire + flux reset existant).
- Une fois qualifié : `status=qualified` (jamais supprimé — piste
  d'audit), l'item sort de la liste. `dismissed` = écarté explicitement
  par le bureau (cas particulier) — sort aussi de la liste.
- Backfill ponctuel au déploiement : synchro manuelle avec `from`
  explicite (30 jours) pour reprendre les commandes en attente actuelles
  (199983371, 199831413, 199783048) et persister leurs items.
- Point d'entrée : lien « Qualification HelloAsso » depuis la page
  Réglages HelloAsso (déjà bureau) ; la maquette 04 fige l'écran.

## 3. Tests (TDD, données fictives uniquement — repo open source)

1. Migration 0052 : upgrade/downgrade sur PG réel (enum + drop/recrée
   table), idempotence.
2. `SOUTIEN_DEFAULT_PERMISSIONS` vide ; `has_permission` : soutien →
   False sur tous les droits ; bureau → tout.
3. Formulaires : rôle soutien → permissions forcées vides (serveur) ;
   rôles autres inchangés.
4. Synchro : item soutien → `User(role=soutien, is_active=False)` +
   `Membership` avec `helloasso_item_id` ; item actif → `role=member` ;
   dédup par item toujours effective (second run → 0 création) ;
   commande ambiguë (2 bénéficiaires sans email, mélange actif/soutien)
   → skip + warning ; notification bureau inclut le rôle suggéré.
5. RBAC effectif (test client) : soutien authentifié → 200 sur
   dashboard + profile, 403 sur une route `permission_required`
   (ex. treasury), 403 sur une route bureau ; bureau inchangé.
6. `list_soutiens` : ne liste que les users rôle soutien + leurs
   adhésions ; la page Soutiens rend (template réécrit).
7. Non-régression : suite complète verte ; `ruff check` + `ruff format`
  ; gates harness (review-gate, pre-push) inchangés.

## 4. Surface minimale

- `app/models/user.py` (enum + constantes + `is_soutien`),
  `app/models/helloasso.py` (suppression `HelloAssoSupporter`),
  `app/models/member.py` (inchangé sauf docstring le cas échéant),
  `app/services/helloasso.py` (chemin unique + rôle),
  `app/blueprints/members/forms.py` (libellés rôles, force permissions
  vides si soutien), `app/blueprints/members/routes.py`
  (`list_soutiens` réécrit),
  `app/blueprints/members/templates/members/soutiens.html` (réécrit,
  maquette d'abord),
  `migrations/versions/0052_rbac_soutien.py`,
  tests unitaires associés.
- Hors périmètre : dashboard, profile, décorateurs existants,
  `HelloAssoSettings`, tâches beat, notifications (hors enrichissement
  rôle), module « annonces » (option b = lot séparé).

## 5. Références

- Maquettes : `specs/mockups/2026-12-10-rbac-soutiens/` — 01 Soutiens
  (liste users rôle soutien), 02 Soutiens vide, 03 formulaire membre
  (états soutien/actif), 04 panel « Qualification HelloAsso » (R7) —
  validées 2026-12-10 (« parfait »).
- Arbitrages : messages utilisateur 2026-12-10 (« 1a 2a 3a 4a » +
  « une qualification manuelle avec nom prénom… fais un petit panel »).
- Hotfix : `specs/2026-12-10-helloasso-hotfix-sync.md` (commit `ed6a659`).
- P2b (choix 1b remplacé par le 4a ci-dessus) :
  `specs/2026-12-09-helloasso-integration.md`.
- Code : `app/models/user.py:23-52,251` ; `app/decorators.py` ;
  `app/blueprints/members/forms.py:20,71-75` ;
  `app/blueprints/members/routes.py:846-857,963-982` ;
  `app/blueprints/dashboard/routes.py:16-24` ;
  `app/services/helloasso.py` (chemins import soutien/actif post-hotfix).