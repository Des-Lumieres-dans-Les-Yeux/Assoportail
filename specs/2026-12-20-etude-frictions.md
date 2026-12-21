# Étude — Frictions et suppressions annulables (Assoportail)

Date : 2026-12-20. Statut : **validée (direction corbeille) par BENETNATH le
2026-12-20** — mise en œuvre : spec `2026-12-20-corbeille-contenu.md` +
maquette `specs/mockups/2026-12-20-corbeille-navbar/` en attente de
validation. Aucun code modifié à ce jour.

Demande user verbatim : « j'aimerais qu'on ajoute une étude des frictions sur
assoportail pour inclure notre nouvelle interaction ».

« Notre nouvelle interaction » = **« Annuler le dernier transfert » de machine**
(commit `0a5e405`, spec `specs/2026-12-11-machines-annuler-transfert.md`,
maquette validée écran par écran, 18 tests) : la seule interaction
d'annulation du portail à ce jour. L'étude mesure l'existant, propose un modèle
de friction graduée à 4 niveaux et cartographie les 45 actions destructives ou
critiques du portail — en positionnant cette interaction comme graine du
niveau « annulation en ligne » (L1).

## 1. Périmètre et méthode

- Inventaire exhaustif des routes destructives/critiques (web htmx + API JSON),
  grep `@bp.route` + mots-clés delete/supprimer/purge/annuler/cancel/dismiss/
  revoke/reset/remove/undo/close/anonymize sur `app/blueprints/*/routes.py`.
- Friction actuelle MESURÉE : attributs `data-confirm` des templates
  (mécanisme global `app/static/js/app.js:48-56`), `confirm(` inline JS,
  modales dédiées, garde-fous métier dans les routes.
- Rôles : `UserRole` = bureau / member / soutien (`app/models/user.py:52-64`) ;
  les routes destructives sont `@bureau_required`.
- Référentiel externe : modèle de friction graduée validé sur diggypaper
  (2026-12-20) — soft delete annulable + corbeille pour les suppressions
  récupérables, modale explicite pour les actions critiques.

## 2. État actuel vérifié (fichier:ligne)

### 2.1 Mécanismes existants

- **`data-confirm` est le mécanisme standard** : écouteur global au niveau
  document (`app/static/js/app.js:48-56`), chargé sur toutes les pages
  (`app/templates/base.html:253`, nonce CSP, conforme à PLAN.md « no inline
  JavaScript »). **39 occurrences** dans les templates (toutes natures
  confondues : suppressions, mais aussi envois, tirages, régénérations).
- **6 `confirm(` inline JS (legacy)** — contredisent PLAN.md §2 :
  `members/detail.html:17` (réinit. mot de passe),
  `centers/requests_list.html:70` (rejet demande),
  `centers/global_guestbook.html:75,124` (feedbacks),
  `events/detail.html:759` (retrait machine), `events/detail.html:935`
  (suppression créneau).
- **Doublon local** : `polls/detail.html:142-144` réimplémente le handler
  `data-confirm` déjà global (à supprimer).
- **Aucun soft delete** : aucun `deleted_at` / `is_deleted` dans `app/models/`.
  Toutes les suppressions web sont définitives (`db.session.delete`), sauf
  deux exemples sains : le dismiss HelloAsso (statut, « jamais supprimés
  (audit) », `members/routes.py:1099`) et le toggle clôture de sondage
  (réversible « clôturé »/« rouvert », `polls/routes.py:318-338`).
- **Une seule annulation** : `machines/routes.py:507` cancel-transfer —
  modale de confirmation puis annulation possible quand on veut (décision user
  2026-12-11), statut machine jamais touché (décision user 2026-12-12).

### 2.2 Inventaire : 45 routes destructives/critiques

Par blueprint : route (fichier:ligne), friction mesurée, nature, proposition.
Niveaux proposés (§3) : L0 aucune friction, L1 annulation en ligne,
L2 confirmation, L3 confirmation justifiée + audit.

#### API JSON — `app/blueprints/api/routes.py` (3)

| Route | Friction actuelle | Nature / réversibilité | Niveau proposé |
|---|---|---|---|
| `DELETE /events/<id>` (:783) | n/a (API, token Bearer) | événement complet ; l'édition passe par supprimer+recréer (pas de PUT) → IDs changent | documenter le contrat machine-à-machine ; parité web via `events.delete` (L2/L3) |
| `DELETE /events/<id>/slots/<slot_id>` (:862) | n/a | créneau + inscriptions associées | idem |
| `DELETE /events/<id>/volunteers/<volunteer_id>` (:981) | n/a | affectation bénévole | idem |

#### auth — `app/blueprints/auth/routes.py` (2)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `reset-password/<token>` GET+POST (:618) | jeton signé = preuve d'autorisation | flux standard e-mail | L0 ✓ |
| `reset-password-admin/<user_id>` POST (:739) | **aucune** | un admin réinitialise le mot de passe d'un tiers | **L2** : confirmation nommant le membre |

#### centers — `app/blueprints/centers/routes.py` (4)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `contacts/<id>/delete` (:798) | data-confirm « Supprimer ce contact ? » (`detail.html:545`) | contact seul, ressaisissable | L2 ✓ (L1 possible) |
| `<center_id>/delete` (:1043) | data-confirm « …irréversible » (`detail.html:26`) | **cascade** « all its related records » | L2 ✓ (message déjà explicite ; préciser le périmètre de la cascade) |
| `signing-requests/<id>/cancel` (:1618) | data-confirm (`detail.html:434`) | annulation de demande (statut) | L2 ✓ |
| `feedbacks/<fb_id>/delete` (:2100) | confirm inline legacy (`global_guestbook.html:75,124`) | feedback public | L2 → migrer vers data-confirm |

#### documents — `app/blueprints/documents/routes.py` (1)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `<document_id>/delete` (:458) | **aucune** | document + fichier stocké | **L2 minimum** ; corbeille (L1 soft) à trancher (§7) |

#### events — `app/blueprints/events/routes.py` (7)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `cashbox/close` (:680) | aucune data-confirm ; formulaire montant + `reconciled_by` (trace) | comptable — clôture/réconciliation | **L2** : confirmer avec le montant saisi |
| `cashbox/reset` (:729) | data-confirm « Annuler la caisse et supprimer toutes les entrées ? » (`detail.html:378`) | comptable — détruit les écritures | **L3** : ajouter le nombre d'entrées supprimées au message |
| `delete` (:787) | data-confirm « Supprimer cet événement ? » (`detail.html:32`) + garde statut `planned` uniquement | cascade (présences, créneaux…) | L2 ✓ (ajouter les compteurs inscrits/créneaux) |
| `attendees/<user_id>/remove` (:888) | **aucune** | désinscription — réinscriptible à l'identique | **L1** : « Inscription retirée — Annuler » |
| `machines/<machine_id>/remove` (:945) | confirm inline (`detail.html:759`) | retrait d'une machine d'un événement — réajoutable | **L1** (annulation en ligne) plutôt que confirm |
| `slots/<slot_id>/delete` (:1019) | confirm inline (`detail.html:935`) | créneau + inscriptions liées | **L2** : ajouter le nombre d'inscrits |
| `volunteers/<volunteer_id>/delete` (:1758) | data-confirm « Supprimer {{ nom }} ? » (`detail.html:164`) | affectation bénévole | L2 ✓ |

#### machines — `app/blueprints/machines/routes.py` (4)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `cancel-transfer` (:507) | **modale + annulation** (« notre nouvelle interaction », `0a5e405`) | annule le dernier transfert, réouvre l'installation précédente | **L1 — référence** |
| `installations/<inst_id>/remove` (:555) | **aucune** | installation + heures bénévoles liées | **L2/L3** : confirmer avec le compte d'heures ; chevauchement partiel avec cancel-transfer |
| `maintenance/<record_id>/delete` (:827) | data-confirm (`_maintenance_record.html:47`) | fiche de maintenance | L2 ✓ (L1 possible) |
| `delete` (:1004) | data-confirm « …irréversible » (`detail.html:29`) | machine complète | L2 ✓ |

#### mailbox — `app/blueprints/mailbox/routes.py` (4)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `rules/<rule_id>/delete` (:403) | data-confirm nommant la règle (`rules.html:55`) | règle de tri, recréable | L2 ✓ (L1 possible) |
| `<email_id>/delete` (:613) | **aucune** | e-mail individuel ; attention à la resynchronisation Gmail (un e-mail purgé peut revenir au sync — à vérifier) | **L2** (ou L1 « Annuler » si la resync ne restaure pas) |
| `purge` (:736) | data-confirm explicatif (`inbox.html:29`) | purge sélective (lus, sans tâche ni événement) puis resync Gmail — récupérable depuis la source | L2 ✓ (ajouter le compte à supprimer au message) |
| `oauth/revoke` (:906) | data-confirm avec conséquence (`inbox.html:37`) | révocable (reconnexion OAuth) | L1/L2 ✓ |

#### mailing — `app/blueprints/mailing/routes.py` (1)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `<campaign_id>/delete` (:462) | data-confirm (`detail.html:30`) | campagne (brouillon vs envoyée : impacts différents) | L2 ✓ (distinguer brouillon/envoyée dans le message) |

#### meetings — `app/blueprints/meetings/routes.py` (2)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `attendees/<user_id>/remove` (:192) | **aucune** | participation — réajoutable | **L1** (annulation en ligne) |
| `delete` (:293) | data-confirm (`detail.html:20`) | réunion (+ procure-verbal ? cascade à vérifier) | L2 ✓ |

#### members — `app/blueprints/members/routes.py` (4)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `helloasso/qualification/<id>/dismiss` (:1099) | statut, jamais supprimé (audit) | qualification | **L0 ✓** (exemple sain existant) |
| `delete` (:1177) | **CSRF seul — aucune confirmation** (`DeleteMemberForm`, `forms.py:209-210`) | **suppression de compte (RGPD)** ; tâches ouvertes transférées (logique de route) | **L3** : confirmation d'irréversibilité + compteurs d'impact (tâches ouvertes, inscriptions à venir) ; option d'anonymisation à trancher (§10) |
| `purge-inactive` (:1286) | data-confirm avec compte (« …{{ candidates \| length }} compte(s) ? …irréversible », `purge_inactive.html:49`) — **mais route GET+POST** | purge groupée de comptes inactifs | **L3 ✓ côté message ; anomalie méthode : POST uniquement** (un GET destructeur = risque CSRF/préfetch) |
| `api-tokens/<token_id>/revoke` (:1382) | data-confirm avec conséquence (`api_tokens.html:137`) | révocable (recréation) | L1/L2 ✓ |

#### polls — `app/blueprints/polls/routes.py` (2)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `close` (:318) | aucune — **toggle réversible** (« clôturé »/« rouvert ») | état | **L0 ✓** (la friction serait disproportionnée) |
| `delete` (:339) | data-confirm « Supprimer définitivement ce sondage et tous les votes ? » (`detail.html:125`) | sondage + votes | L2 ✓ (supprimer le handler local doublon :142-144) |

#### social — `app/blueprints/social/routes.py` (3)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `posts/<id>/delete` (:219) | data-confirm (`detail.html:37`) | post local (le post plateforme publié reste en ligne — à vérifier) | L2 ✓ |
| `posts/<id>/images/<img_id>/delete` (:429) | data-confirm « Retirer cette image ? » (`detail.html:161`) | image d'un post | L2 ✓ (corbeille possible §7) |
| `accounts/<account_id>/delete` (:616) | data-confirm avec conséquence (`accounts.html:112`) | révocable (reconnexion OAuth) | L1/L2 ✓ |

#### tombola — `app/blueprints/tombola/routes.py` (3)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `anonymize` (:121) | data-confirm « …Cette action est IRRÉVERSIBLE » (`detail.html:429`) + garde idempotente | **effacement RGPD assumé** (noms/e-mails effacés, numéros de billets conservés) | **L3 ✓** (ajouter le nombre de billets anonymisés au message) |
| `delete` (:328) | data-confirm « …tous ses billets ? …irréversible » (`detail.html:51`) | tombola + billets | L3 ✓ (message déjà conforme) |
| `media/<doc_id>/delete` (:517) | data-confirm « Supprimer ce média ? » (`detail.html:399`) | média | L2 ✓ (corbeille possible §7) |

#### treasury — `app/blueprints/treasury/routes.py` (5)

| Route | Friction actuelle | Nature | Niveau proposé |
|---|---|---|---|
| `transactions/<id>/delete` (:213) | data-confirm « Supprimer cette transaction ? » (`detail.html:39`) | **comptable — définitif, pas d'écriture inverse** | **L3** : montant + date au message ; écrire une contre-écriture à trancher (§10) |
| `config/cerfa/<tpl_type>/delete` (:459) | data-confirm « Supprimer ce modèle ? » (`config.html:244`) | config recréable | L2 ✓ (L1 possible) |
| `config/logo/delete` (:500) | data-confirm (`config.html:154`) | config | L2 ✓ |
| `config/signature/delete` (:536) | data-confirm (`config.html:187`) | config | L2 ✓ |
| `tags/<tag_id>/delete` (:712) | **aucune** | tag, recréable | **L2** (ou L1 — recréable à l'identique) |

### 2.3 Synthèse chiffrée

- 45 routes inventoriées ; friction mesurée : **39 `data-confirm`** (toutes
  natures), **6 confirm inline legacy**, **1 modale d'annulation**
  (cancel-transfer), le reste **sans friction**.
- **Zéro soft delete** sur tout le modèle de données.
- Gaps sans aucune friction : `members.delete` (RGPD !), `documents.delete`,
  `machines installations remove`, `mailbox email delete`,
  `auth reset-password-admin`, `treasury tags delete`,
  `events attendees remove`, `meetings attendees remove`, `events cashbox close`.

## 3. Modèle de friction graduée (proposition)

Principe : **la friction est proportionnelle à la perte de données, pas à la
visibilité du bouton** (modèle validé sur diggypaper 2026-12-20, adapté au
portail).

- **L0 — Aucune friction.** Action réversible par nature (toggle, statut qui
  n'écrase pas) ou preuve d'autorisation intégrée (jeton e-mail). Exemples
  existants sains : toggle clôture de sondage, dismiss HelloAsso.
- **L1 — Annulation en ligne (« notre nouvelle interaction »).** L'action
  s'exécute immédiatement, suivie d'une affordance « Annuler » (flash + action
  inverse). Pour les actions où annuler = restaurer l'état exact. Graine :
  cancel-transfer (`0a5e405`). Fenêtre : « quand on veut » (décision user
  2026-12-11) ou bornée — à trancher (§10).
- **L2 — Confirmation explicite (`data-confirm`).** Message nommant l'objet ET
  la conséquence (cascade, fichiers, personnes). Mécanisme global existant —
  aucun nouvel outillage.
- **L3 — Confirmation justifiée + audit.** Pour l'irréversible, le groupé, le
  comptable et le RGPD : compteurs d'impact dans le message, mention
  d'irréversibilité, trace serveur (qui/quand). Purge admin = L3 maximale.

## 4. Généralisation de « notre nouvelle interaction » (L1)

Le portail a déjà l'infrastructure : flash + action inverse, sans nouvel
outillage JS. Candidatures naturelles (annuler = restaurer l'état exact,
données faible volume) :

1. `events attendees remove` — annuler = réinscrire (réutilisabilité de la
   route d'inscription existante).
2. `events machines remove` — annuler = ré-affecter la machine.
3. `meetings attendees remove` — annuler = ré-ajouter.
4. `machines installations remove` — annuler = recréer l'installation (le
   cancel-transfer prouve que le calcul d'annulation est faisable).
5. `treasury tags delete` / config cerfa — annuler = recréer (données du
   flash conservées en session).
6. `mailbox email delete` — annuler = restaurer, OU laisser la resync Gmail
   faire (comportement à vérifier d'abord).

Chaque candidat L1 = mini-spec comme cancel-transfer (maquette écran, effet,
droits, tests) — pas de lot groupé aveugle.

## 5. Gaps et anomalies (priorisés)

- **P1 — `members.delete` sans confirmation** (CSRF seul) : suppression de
  compte = exercice du droit à l'effacement RGPD, irréversible, avec cascade
  métier (tâches ouvertes transférées). → L3.
- **P1 — `purge-inactive` exposée en GET+POST** : un GET destructeur est
  déclenchable par préfetch de navigateur/scan de lien. → POST uniquement
  (corriger la signature de route), message L3 déjà bon.
- **P1 — `documents.delete` sans friction** : fichier + enregistrement. → L2
  minimum, corbeille à trancher (§7).
- **P2 — `machines installations remove` sans friction** (heures bénévoles
  liées). → L2/L3 avec compte d'heures.
- **P2 — `mailbox <email_id>/delete` sans friction** ; vérifier d'abord
  l'interaction avec la resync Gmail (restaurerait-il l'e-mail ?).
- **P2 — `auth reset-password-admin` sans friction** ; `treasury tags delete`
  sans friction. → L2.
- **P3 — 6 confirm inline legacy** contre PLAN.md « no inline JavaScript » →
  migrer vers `data-confirm` (mécanisme global déjà en place).
- **P3 — doublon du handler data-confirm** dans `polls/detail.html:142-144`
  (le global `app.js` couvre déjà) → supprimer.
- **P3 — messages à enrichir** (compteurs d'impact) : cashbox reset (nb
  d'entrées), slots delete (nb d'inscrits), event delete (inscriptions),
  tombola anonymize (nb de billets), transaction delete (montant + date).

## 6. Ce qui est déjà conforme (à ne pas « re-corriger »)

- Le mécanisme `data-confirm` global + sa couverture (39 occurrences) :
  socle L2 en place, conforme PLAN.md.
- Les messages « …irréversible » avec nom d'objet (centre, machine, tombola,
  purge inactive avec compteur) : bonne pratique L2/L3 déjà présente.
- Les exemples L0 sains (toggle sondage, dismiss HelloAsso « jamais supprimés
  (audit) ») : la friction n'est pas toujours la bonne réponse.
- cancel-transfer : fenêtre « annulable quand on veut », statut jamais touché
  (décisions user 2026-12-11/12) — à conserver telles quelles comme référence.

## 7. Corbeille / soft delete pour les objets « contenu » (question ouverte)

diggypaper a validé (2026-12-20) le motif : soft delete + corbeille commune
annulable pour les contenus. Sur Assoportail, les candidats seraient :
documents, médias tombola, images de posts social, feedbacks. Coût : migration
(`deleted_at`), requêtes à filtrer, purge planifiée (beat). Bénéfice : L1
naturel pour ces objets. Alternative : hard delete + L2/L3 (friction
suffisante vu les volumes faibles attendus d'une asso). **Décision bureau
requise** — l'étude ne préjuge pas.

## 8. Parité API

`DELETE /api/v1/events*` (3 routes) sert au workflow machine-à-machine ;
l'édition d'un événement passe par supprimer+recréer (pas de PUT, IDs qui
changent — comportement connu). L'étude ne propose PAS de friction côté API
(la friction appartient à l'UI web) mais note : si `events.delete` web monte
en L3 avec compteurs, le contrat API doit au minimum documenter la cascade
(qu'est-ce qui part avec l'événement ?).

## 9. Proposition de découpage (si l'étude est validée)

- **Lot 1 — anomalies P1** : `members.delete` → L3 ; `purge-inactive` → POST
  seul ; `documents.delete` → L2. + migration des 6 confirm inline vers
  data-confirm + suppression du doublon polls. Petits lots TDD, spec par lot.
- **Lot 2 — L1 annulations** : candidats §4, un par mini-spec (maquette +
  effet + droits + tests), dans l'ordre d'impact bureau.
- **Lot 3 (optionnel) — corbeille contenu** : §7 si le bureau le valide.
- Chaque lot : spec `specs/YYYY-MM-DD-*.md`, TDD via OpenCode, gates harness
  (ruff check + format avant push, `verify_clean`), maquette validée avant
  code visuel.

## 10. Questions ouvertes (bureau / user)

1. **Fenêtre d'annulation L1** : « quand on veut » (comme cancel-transfer) ou
   bornée (24 h / 7 jours) ?
2. **Corbeille contenu** (§7) : voulue pour documents/médias/images, ou hard
   delete + L2/L3 ?
3. **Suppression de membre** : anonymisation (RGPD) en alternative au hard
   delete ? Quels compteurs d'impact afficher (tâches ouvertes, inscriptions
   à venir, dons HelloAsso liés) ?
4. **purge-inactive** : seuil d'inactivité actuel + notification aux membres
   avant purge ?
5. **Comptabilité** : suppression de transaction = simple L3, ou écriture
   inverse (contre-écriture) pour la traçabilité ?
6. **E-mails** : le delete d'un e-mail individuel doit-il survivre à la
   resync Gmail (comportement à vérifier dans le code de polling) ?

## 11. Contexte vérifié (références principales)

- Mécanisme data-confirm : `app/static/js/app.js:48-56`,
  `app/templates/base.html:253`.
- Cancel-transfer : `app/blueprints/machines/routes.py:507`,
  `app/blueprints/machines/templates/machines/detail.html`,
  `app/models/machine.py`, `tests/unit/test_machine_cancel_transfer.py`
  (18 tests), spec `specs/2026-12-11-machines-annuler-transfert.md`, commit
  `0a5e405`.
- DeleteMemberForm « CSRF-only » : `app/blueprints/members/forms.py:209-210`.
- purge-inactive GET+POST : `app/blueprints/members/routes.py:1286`,
  message avec compteur `members/templates/members/purge_inactive.html:49`.
- Anonymisation RGPD tombola : `app/blueprints/tombola/routes.py:121-152`
  (« wipe all personal data, keep only ticket numbers. Irreversible »,
  garde idempotente `is_anonymized`).
- Garde événement : `app/blueprints/events/routes.py:787-801` (statut
  `planned` uniquement).
- Rôles : `app/models/user.py:52-64` (bureau / member / soutien).
- PLAN.md §2 : anglais pour le code, français pour l'UI, « no inline
  JavaScript ».