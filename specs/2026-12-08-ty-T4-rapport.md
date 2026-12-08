# Rapport tranche T4 — ORM modèles + bug migration (53 diagnostics) — 2026-12-08

Plan : `specs/2026-12-08-ty-plan.md` — tranche T4 (`app/models/**`, `app/audit.py`,
migration `13fce828266e…`) + les 2 fils différés par T3. Règles du lot : pas de
git mutateur ; sémantique d'exécution inchangée sauf déviation documentée
(MD-11 + contrat API) ; aucun `ty: ignore` hors MD-3/MD-5 ; aucune nullabilité
DB modifiée ; aucun alembic nouveau hors correctif MD-11.

## Résultat

- `ty check .` : **53 → 0** (`All checks passed!`, exit 0). Réconciliation :
  le plan comptait 52 pour T4 (50 `models/**` + 1 `audit.py` + 1 migration) ;
  le compte mesuré au début du lot est **53** = 52 + le fil différé T3
  `api/routes.py:173` (contrat API, absorbé ci-dessous).
- **Aucun abandon.** Les 53 sont absorbés ; la sonde MD-5 (alias
  `TYPE_CHECKING`) a été tentée, mesurée, puis **rejetée et revertée** —
  voir « unsupported-base ».
- Ratchet : `specs/ty-baseline.txt` descend de 53 à **0** (entier seul,
  format conservé). Gate pre-push **non touché** (T5, déclenché par le
  mainteneur) — vérifié : `scripts/pre-push` est toujours en « phase rapport »
  et ne lit même pas la baseline (câblage prévu T5).
- 26 fichiers modifiés (+120/−70) : 22 `app/` (models + audit + 4 fichiers
  blueprint/schema + migration), `tests/test_api.py`, `specs/ty-baseline.txt`,
  plan. 48 `ty: ignore` ajoutés (tous MD-5, commentés), 1 assert MD-1.

## Familles résolues

### unsupported-base ×48 — MD-5 (ignore documenté par ligne de classe)

Inventaire mesuré : 47 classes dans `app/models/**` + `AuditLog`
(`app/audit.py:44`). Metaclass Flask-SQLAlchemy (`type[_FSAModel]`) non
comprise par ty — runtime correct (vérifié par la sonde ci-dessous).

**Sonde alias `TYPE_CHECKING` (tentée, puis revertée)** : création de
`app/models/_types.py` (alias `ModelBase` : `DeclarativeBase` sous
TYPE_CHECKING, `db.Model` au runtime) + conversion de `task.py` (2 classes) →
ty 53 → 50, **zéro diagnostic neuf** ; runtime vérifié (`create_app('dev')`,
base de `Task` = `DefaultMeta`, 62 tables au metadata). Conversion témoin
supplémentaire `ApiToken` (même pattern) → **2 `missing-attribute` neufs** :
`ApiToken.query` aux sites `app/blueprints/members/routes.py:991,1028`.
`query` est un `ClassVar` **propre à FSA** (`flask_sqlalchemy/model.py`,
`class Model`), absent de `DeclarativeBase` — l'alias SQLAlchemy public
casse donc un membre réel utilisé par l'app.

Alternative évaluée et rejetée sans conversion : s'aligner sur les internes
FSA (`flask_sqlalchemy.model.Model` / `_FSAModel`) — chemin **non ré-exporté**
par `flask_sqlalchemy/__init__.py` (qui n'exporte que `SQLAlchemy`) ; figer
les modèles sur un interne fragiliserait le lot aux mises à jour FSA
(l'extension déprécie déjà sa surface publique en 3.2).

**Décision** : revert de la sonde (`task.py`, `api_token.py` restaurés,
`_types.py` supprimé) et application du repli documenté MD-5 (spec
2026-12-04) : `# ty: ignore[unsupported-base]  # MD-5 : metaclass FSA` sur
chaque ligne de classe (48 sites). Chaque ligne vérifiée ≤ 100 caractères
(E501 ruff), ruff check + format verts.

### invalid-type-form ×3 — MD-7 (ombrage de `date`)

Cause racine unique : l'attribut de classe nommé `date`
(`MaintenanceRecord.date`, `Transaction.date`) **ombrage l'import
`datetime.date` dans le corps de classe** — les annotations situées après
résolvaient vers la colonne au lieu du type Python.

- `app/models/machine.py` : import aliasé `date as date_type` ; sites mis à
  jour : `purchase_date` (72), `last_checked_at` (75), `candidates: list`
  (122), `date.today()` (134), `date` (250), `resolved_at` (260),
  `installed_at` (183), `removed_at` (184) — les 4 derniers révèlés par
  ruff F821 une fois l'import aliasé (ils n'étaient pas cassés ty car
  situés avant l'ombrage, mais devenaient undefined).
- `app/models/treasury.py` : idem, site 96.
- **Diagnostic démasqué en cascade** : `app/blueprints/treasury/routes.py:183`
  (`transaction.date = form.date.data`) — une fois l'annotation résolue,
  l'assignation `date | None` (stubs wtforms) → colonne `Mapped[date]`
  devient une `invalid-assignment`. Absorbé par MD-1 :
  `assert form.date.data is not None  # DataRequired` (validateur présent,
  `treasury/forms.py:85`), même motif que les asserts voisins de la fonction.
- `app/blueprints/machines/routes.py:608` (`date=form.date.data`, kwarg
  constructeur) : aucun diagnostic ty — non touché.

### Migration `13fce828266e` downgrade — MD-11 (seule déviation de comportement du lot)

Bug latent réel (alembic auto-généré) : `batch_op.drop_constraint(None,
type_="foreignkey")` dans le downgrade → `sqlalchemy.exc.CompileError:
Can't emit DROP CONSTRAINT ... it has no name` (exit 1, transaction entière
annulée). Nom réel de la FK relevé en base : **`mailing_recipients_center_id_fkey`**
(convention PG par défaut pour une contrainte auto-générée, confirmé dans
`pg_constraint` après re-upgrade). Correctif : le nom réel + commentaire
d'explication (4 lignes). Rien d'autre dans la migration n'a été touché.

**Vérification empirique** sur base jetable `assoportail_alembic_tmp` créée
via psql sur l'instance 55440 (conteneur `assoportail-db-1` **intact**,
base **détruite** en fin de lot — obligation du lot remplie) :

1. avant correctif : downgrade → `CompileError` reproduit (exit 1, rollback complet) ;
2. après correctif : downgrade → exit 0 propre ;
3. `flask db upgrade head` : chaîne complète 0001 → 0045, exit 0.

### Fils différés T3 (2)

1. **`app/blueprints/api/routes.py:173` — contrat API `EventOut.created_by_id`.**
   Correctif propre = contrat nullable (pas un cast masquant) :
   `app/blueprints/api/schemas.py:94` `created_by_id: int | None = None`
   (+ commentaire). Aucune changement dans `routes.py` : la route passe
   `event.created_by_id` qui est déjà `Mapped[int | None]` (FK nullable,
   `ON DELETE SET NULL`, `event.py:83`). OpenAPI (SpecTree,
   `@spec.validate(resp=Response(HTTP_200=EventOut, …))`) suit le schéma
   pydantic automatiquement ; aucun client zod/TS dans le repo.
   **Changement de contrat documenté : 500 (`ValidationError` pydantic sur
   événement orphelin) → 200 avec `created_by_id: null`.** Nouveau test
   `tests/test_api.py::TestGetEvent::test_get_event_created_by_null_after_creator_deleted` :
   utilisateur créateur **jetable** distinct (pas le propriétaire du token —
   `ApiToken.user_id` est `ON DELETE CASCADE`, supprimer le propriétaire
   du token donnerait 401 au lieu de tester le contrat), événement créé,
   `session.delete(creator)` + commit (SET NULL côté PG), GET → 200 +
   `created_by_id is None`. Compte api : 58 → **59**.
2. **`app/models/task.py:118` — `Task.due_date`.** Vérité migrations :
   `0001_squash.py:586` `sa.Column("due_date", sa.Date(), nullable=True)` →
   la colonne DB est `DATE` nullable ; `wtforms DateField` produit des
   `date`. Correctif minimal = **l'annotation** (jamais la DB) :
   `Mapped[date | None]` + import `date` ; docstring « date calendaire,
   nullable » ; le **cast no-op T3 est retiré** (`app/blueprints/tasks/routes.py:226`
   : assignation directe, `DateField` donne `date | None`) ; bloc de
   commentaire MD-4 mis à jour.

## Audit borné — annotations Mapped ↔ migrations (constats seulement)

Méthode : base jetable `assoportail_alembic_tmp` (55440, créée puis détruite)
sous `flask db upgrade head` → dump `information_schema` (482 lignes) →
comparaison par colonne (script `/tmp/opencode/audit_mapped.py`) :
annotation `Mapped[…]` (AST des modèles) vs `nullable` déclaré (metadata
SQLAlchemy) vs base migée. **454 colonnes comparées, 29 de la famille
date/datetime.**

Résultats :

- **0 divergence d'optionalité** annotation ↔ `nullable` déclaré.
- **0 divergence de type** date/datetime sur les 29 colonnes (correctif
  `task.py:118` confirmé ; aliases `date_type` machine/treasury gérés).
- `User.totp_secret` « sans annotation » : **faux positif du script** —
  l'attribut s'appelle `totp_secret_encrypted` (nom de colonne passé en
  positionnel à `mapped_column("totp_secret", …)`, `user.py:114`) ; il est
  annoté.
- **7 divergences de nullabilité modèle ↔ DB, signalées, NON corrigées** :

  | Colonne | Modèle | DB (migration 0040) |
  |---|---|---|
  | `meetings.created_by_id` | `Mapped[int]`, FK `CASCADE` | nullable, `SET NULL` |
  | `social_accounts.connected_by_id` | idem | idem |
  | `social_posts.created_by_id` | idem | idem |
  | `polls.created_by_id` | idem | idem |
  | `tasks.created_by_id` | idem | idem |
  | `poll_votes.user_id` | idem | idem |
  | `task_comments.author_id` | idem | idem |

  Cause : la migration `0040_users_fk_on_delete_policy` (RGPD) fait
  `ALTER COLUMN … DROP NOT NULL` + recrée les FK en `ON DELETE SET NULL`
  (lignes 52-59) ; les 7 modèles n'ont jamais été alignés (exemple
  `task.py:92-94` : `Mapped[int]` + `ondelete="CASCADE"` + `nullable=False`
  dans le metadata). `events.created_by_id` est déjà aligné
  (`Mapped[int | None]` + `SET NULL`) — c'est pourquoi le correctif de
  contrat API ci-dessus n'a eu aucune cascade.

  **Conséquence réelle (à tranche future)** : le schéma `create_all`
  (utilisé par les tests) est **plus strict que la prod migée** sur ces 7
  tables — `NOT NULL` + `CASCADE` au lieu de nullable + `SET NULL` : la
  politique RGPD « la ligne survive, l'auteur est oublié » n'est pas
  testable en l'état sur ces tables (suppression d'utilisateur en test =
  CASCADE destructif, en prod = SET NULL). Non corrigé ici : aucun alembic
  nouveau dans ce lot ; passer les 7 annotations en `Mapped[int | None]`
  cascade des diagnostics ty chez les appelants (même mécanisme que le fil
  api) — lot dédié avec balayage des sites appelants requis.

## Contradictions notées (non tranchées silencieusement)

1. **Gate « `pytest tests/api -q` (162 verts minimum) »** (instruction du
   lot) : le répertoire `tests/api/` **n'existe pas** dans le repo. Le jeu
   api réel = `tests/test_api.py` + `test_api_management.py` +
   `test_api_tokens.py` = 58 tests (59 après le test contrat), + `tests/smoke`
   = 51 → **109** au total. Aucun jeu réalisable n'atteint 162. Invariance
   assurance : mêmes comptes avant/après par jeu (+1 test ajouté
   volontairement, documenté). Contradiction signalée au mainteneur, non
   résolue ici.
2. **Message d'erreur D3 du conftest** (déjà noté au plan, §Environnement) :
   le message cite `assoportail_dev` comme exemple wiki ; la spec 2026-12-04
   et la baseline prouvée (430 passed) utilisent `assoportail_test` ;
   `clean_db` tronque TOUTES les tables — viser la base dev détruirait les
   données de dev. Le lot utilise `assoportail_test` (les deux bases
   existent sur l'instance 55440, vérifié 2026-12-08).

## Gates (toutes exécutées, sorties dans la conversation)

- `unset VIRTUAL_ENV; ty check .` → **0 diagnostic**, exit 0.
- `ruff check .` → All checks passed ; `ruff format --check .` → 192 fichiers
  déjà formatés.
- `pytest tests/unit -q -m "not accessibility"` (exports D3) → **469 passed**
  (232.94s) — exactement la référence T2/T3.
- `pytest tests/test_api.py tests/test_api_management.py tests/test_api_tokens.py -q`
  → **59 passed** (33.12s) = 58 + 1 test contrat.
- `pytest tests/smoke -q` → **51 passed** (18.25s) — inchangé.
- `flask db heads` → **`0045 (head)`** — tête unique.
- MD-11 : downgrade + `upgrade head` vérifiés sur base jetable (voir
  ci-dessus), base détruite.

## Ratchet

`specs/ty-baseline.txt` : `53` → `0` (entier seul). Le ratchet est arrivé à
zéro : T5 (bascule pre-push bloquant + figeage baseline) reste la dernière
tranche, **déclenchée par le mainteneur** — hook non touché dans ce lot.

## Ignore MD-5 posés (48 — tous commentés, même justifiant)

| Fichier | Nb | Fichier | Nb |
|---|---|---|---|
| `app/models/event.py` | 10 | `app/models/mailing.py` | 2 |
| `app/models/social.py` | 5 | `app/models/tombola.py` | 2 |
| `app/models/email.py` | 5 | `app/models/task.py` | 2 |
| `app/models/center.py` | 5 | `app/models/api_token.py` | 1 |
| `app/models/poll.py` | 3 | `app/models/audit.py` | 1 |
| `app/models/machine.py` | 3 | `app/models/config.py` | 1 |
| `app/models/treasury.py` | 2 | `app/models/document.py` | 1 |
| `app/models/member.py` | 1 | `app/models/meeting.py` | 1 |
| `app/models/push_subscription.py` | 1 | `app/models/user.py` | 1 |
| `app/models/volunteer_credit.py` | 1 | | |

Commentaire uniforme : `# MD-5 : metaclass FSA` (raccourci du justifiant
complet MD-5 de la spec 2026-12-04, qui autorise explicitement ce repli :
« `# ty: ignore[unsupported-base]` au cas par cas sur les lignes de classe
(48 sites, commentaire une ligne) »).

## Ce que cette tranche n'a pas fait

- Aucun alembic nouveau (seul le correctif downgrade MD-11) ; aucune
  nullabilité DB modifiée.
- Les 7 divergences d'audit non corrigées (lot dédié — voir audit borné).
- T5 non déclenché : pre-push reste en phase rapport, baseline non câblée.
- `tests/accessibility/` intouché (12 tests, skip CI).
- Aucun commit (règle du lot) ; modifications laissées dans l'arbre de
  travail pour review du diff + `scripts/review.py record`.
