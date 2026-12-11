# Spec — HelloAsso P2b : membres de soutien + réglages portail

Date : 2026-12-09. Suite de `specs/2026-12-09-helloasso-integration.md` (§5 P1/P2
commitées — P2 = `4267b22`) et de `specs/2026-12-09-helloasso-p2-rapport.md`.

## Décisions utilisateur (2026-12-09, verbatim)

- « dans l'adhésion 2027, on a mis deux possibilité : membre de soutien ou membre
  actif. seul les membres actifs auront un compte portail. »
- « il faudrait pouvoir définir les réglages helloasso dans le portail, pour ne
  rien hardcoder car on a mis en open-source le code. »
- Arbitrages tranchés par l'utilisateur (« 1b 2a ») :
  - **1-b** : les soutiens SONT importés dans le portail, sans compte, avec un
    affichage dédié.
  - **2-a** : la page réglages portail porte les règles métier uniquement
    (mapping actif/soutien, activation de la synchro, date de départ) ; les
    credentials (clientId/secret) restent dans le `.env` du serveur, jamais
    dans l'UI.

## Faits vérifiés (2026-12-09, avant rédaction de cette spec)

- Swagger public officiel `api.helloasso.com/v5` (téléchargé et inspecté) :
  l'endpoint `/organizations/{organizationSlug}/orders` (celui déjà appelé par
  le client) renvoie `Order` avec `items: OrderItem[]`, et **`OrderItem` porte
  un champ `name`** (nom du produit) — avec `id`, `amount`, `state`, `type`,
  `user`, `priceCategory`, `tierDescription`, etc. Le mapping actif/soutien par
  nom d'item est donc possible sur les données déjà reçues.
- Le modèle pydantic `HelloAssoItem` (`app/services/helloasso.py`, classe à
  ~:88) ne capte aujourd'hui que `id`, `amount`, `state`, `type`, `order`,
  `user` — le `name` de l'API est jeté à la parsing.
- Sync actuelle (P2 commitée) : filtre items `type == "Membership"` +
  `state == "Processed"` → dédup par `helloasso_order_id` (au niveau COMMANDE)
  → rattachement par email du bénéficiaire (item.user sinon payer) → compte
  inconnu créé `is_active=False` + email au bureau → `Membership`
  (expiration = date commande + 365 j, `MEMBERSHIP_DURATION_DAYS`).
- Alembic : head = **0049**. `app/models/helloasso.py` contient
  `HelloAssoCredentials` + `HelloAssoSyncState` (patterns ligne unique).
- `AssociationConfig` (`app/models/config.py`) : pattern singleton + `.get()`
  auto-création — modèle de la table réglages.
- Tests P1+P2 (27) : les fixtures d'items n'ont PAS de champ `name` — le
  comportement par défaut doit rester compatible (voir R4).

## §1 — P2b-1 (ce run) : données + synchro

### R1 — Nom d'item
`HelloAssoItem` gagne `name: str | None = None` (défensif : absent → None).
Aucun changement de comportement quand le nom est absent.

### R2 — Table `helloasso_supporters` (migration 0050)
Soutiens importés SANS compte portal. Colonnes :
- `id` Integer PK ;
- `helloasso_item_id` Integer NOT NULL **UNIQUE** (id d'item API — clé de dédup ;
  l'id d'item est unique dans HelloAsso d'après le swagger et le docstring
  existant) ;
- `helloasso_order_id` String(100) NOT NULL, indexé, PAS unique (plusieurs
  items soutien dans une commande possible) ;
- `first_name` / `last_name` String(100) NOT NULL ; `email` String(254) NOT NULL
  — bénéficiaire = `item.user` sinon `payer` (même règle que le chemin actif) ;
- `amount` — MÊME type que `Membership.amount` (vérifier la colonne dans
  `app/models/member.py` avant d'écrire la migration) ;
- `order_date` Date NOT NULL ; `started_at` Date NOT NULL ; `expires_at`
  Date NOT NULL = order_date + 365 j (même règle que Membership) ;
- `created_at` DateTime(timezone=True) NOT NULL, défaut now UTC.
Downgrade symétrique. **Aucune modification de la table `memberships`** (voir MD-A).

### R3 — Table `helloasso_settings` (migration 0050, ligne unique id=1)
Réglages métier saisis en portail (décision 2-a) :
- `id` Integer PK ;
- `sync_enabled` Boolean NOT NULL défaut **True** ;
- `supporter_patterns` Text NOT NULL défaut `'[]'` — liste JSON de sous-chaînes
  (insensibles à la casse) identifiant les items « soutien » ;
- `start_date` Date NULL — date de départ du premier run (priorité sur le flag
  env, voir R7) ;
- `updated_at` DateTime(timezone=True) NOT NULL.
Classmethod `get()` sur le pattern `AssociationConfig.get()` (auto-création).

### R4 — Classification actif / soutien (dans la synchro)
Pour chaque item `Membership` + `Processed` :
- patterns non vides : le `name` (mis en minuscules) CONTIENT une des patterns
  (aussi en minuscules) → **SOUTIEN** ; sinon → **ACTIF** ;
- patterns absents / vides / JSON illisible (→ warning loggé) : **tout ACTIF**
  (comportement P2 préservé par défaut) ;
- `name` None alors que des patterns sont configurés : ACTIF + warning.

### R5 — Import des soutiens
SOUTIEN : upsert dans `helloasso_supporters`, dédup par `helloasso_item_id`
(existant → skip silencieux). **Aucun `User`, aucun `Membership`, aucun email
au bureau** pour un soutien. ACTIF : chemin P2 existant, inchangé (compte en
attente + email bureau + Membership + dédup commande).

### R6 — Watermark
Le watermark (`helloasso_sync_state.last_order_date`) avance à la date de
commande MAX importée, qu'elle soit ACTIF ou SOUTIEN — un run sans aucun actif
mais avec des soutiens ne doit pas re-scruter éternellement la même fenêtre.

### R7 — Priorité `from_date`
`_resolve_from_date` devient : paramètre explicite > watermark stocké >
**`helloasso_settings.start_date`** > flag env `HELLOASSO_SYNC_FROM` > défaut
now−30 j. Le portail prime sur le `.env` (décision 2-a : les réglages métier
vivent dans le portail).

### R8 — Activation de la synchro (tâche)
`tasks.sync_helloasso` : si `helloasso_settings.get().sync_enabled` est False →
skip propre (message type « synchro désactivée dans les réglages portail »),
même pattern que le skip sans credentials. Pas de ligne settings → activé
(rétrocompatibilité).

### R9 — Tests (TDD ; httpx mocké à la frontière ; aucun réseau)
Nouveau fichier `tests/unit/test_helloasso_supporters.py` :
- classification : substring insensible à la casse ; patterns vides → tout actif ;
  `name` None avec patterns → actif + warning ;
- import soutien : ligne `helloasso_supporters` créée (champs + expires =
  commande + 365 j), AUCUN User / Membership / email bureau ;
- dédup : second run avec le même item → 0 nouvel import, watermark inchangé
  par ce re-fetch ;
- commande mixte (1 item actif + 1 item soutien) : les deux routés
  correctement (Membership + compte en attente d'un côté, soutien de l'autre) ;
- watermark : run soutien-seul → watermark avancé à la date de commande ;
- tâche désactivée (`sync_enabled=False`) → skip propre, 0 appel API ;
- priorité : `start_date` settings bate le flag env (et le watermark bate la
  start_date — priorité MD-3 inchangée) ;
- non-régression : `test_helloasso_oauth.py` + `test_helloasso_sync_p2.py`
  (27 tests) verts sans modification (fixtures sans `name` → chemin actif).

## §2 — P2b-2 (run suivant, HORS PÉRIMÈTRE ici)
Pages portail (bureau uniquement) : (a) réglages HelloAsso — `sync_enabled`,
`supporter_patterns`, `start_date`, affichage du watermark courant ;
(b) affichage dédié « soutiens » — liste nom, email, montant, date commande,
expiration, n° commande. Les credentials ne sont JAMAIS saisis ni affichés dans
le portail (décision 2-a).

## Micro-décisions (tranchées par l'assistant — surface minimale, réversibles)
- **MD-A** : table dédiée `helloasso_supporters` AU LIEU de `Membership.user_id`
  nullable (littéral de l'option 1-b). Raison : un FK nullable obligerait à
  auditer chaque requête joint User (liste membres, expirations, certificats,
  statistiques…) pour la sécurité NULL — rayon d'explosion inutile ; la table
  dédiée donne le même résultat utilisateur (soutiens importés, sans compte,
  affichage dédié) avec zéro risque de régression. Déviation documentée du
  littéral de l'option, arbitrage technique réversible.
- **MD-B** : `supporter_patterns` = sous-chaînes insensibles à la casse
  (flexible entre années : « soutien » capture « Membre de soutien 2027 » puis
  « … 2028 ») ; défaut vide = tout actif (comportement P2 préservé jusqu'à
  configuration).
- **MD-C** : les settings portail priment sur le flag env (R7) — le portail est
  la source de vérité des règles métier (décision 2-a) ; le flag env reste un
  repli.
- **MD-D** : le watermark avance sur les imports soutien aussi (R6).
- **MD-E** : dédup soutien par `helloasso_item_id` (unique par item) et non par
  commande (commandes mixtes possibles).
- **MD-F** : le durcissement de la revue P2 (mask_email dans les logs, digest
  N×M, préambule notification, SETNX, allowlist BASE_URL, TTL, garde json(),
  piège conftest) = lot **P2c** séparé — PAS dans ce run.

## Hors périmètre
Structure de `Membership` (aucune modification de colonne/FK) ; credentials dans
le portail (interdit par 2-a) ; P3 à P6 ; P2c (durcissement) ; route
`add_helloasso_membership` (déclaration manuelle existante) ; UI (P2b-2).

## Contraintes générales
Style ponytail (surface minimale, aucune dépendance nouvelle) ; TDD strict ;
aucun commit/push/réseau sortant pendant le run ; secrets = fakes uniquement,
aucun `.env` réel lu ; migration 0050 `down_revision = "0049"` ; tests sans
fuite de config ; suite complète en dernier, attendue en foreground.