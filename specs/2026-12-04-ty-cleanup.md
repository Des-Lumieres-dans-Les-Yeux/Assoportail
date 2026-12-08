# Nettoyage ty — 316 diagnostics → 0 (2026-12-04)

## Contexte

Le harnais a intégré `ty` (phase RAPPORT : le hook pre-push affiche le compte sans
bloquer). Assoportail porte **316 diagnostics réels** (baseline environnement propre).

## Environnement d'exécution (pitfalls machine — OBLIGATOIRE)

- **Python 3.12** (`python3.12 -m venv .venv` — DÉJÀ CRÉÉ à la racine du repo).
  NE PAS recréer avec `python3` (3.14) : greenlet 3.1.1 (pinné) n'y build pas
  (issue python-greenlet#493) → installation requirements impossible.
- **ty et lint** depuis la racine : `unset VIRTUAL_ENV; ty check .` (le VIRTUAL_ENV
  hérité de la session pointe vers un `.nanobot` mort — sans `unset`, +196
  diagnostics d'import fantômes : 512 au lieu de 316).
- **pytest** : depuis la racine, avec les services dev du compose sur ports
  décalés (DÉJÀ LANCÉS — db sur 55440, redis sur 56380) :
  `export TEST_DATABASE_URL="postgresql://assoportail:devpassword@127.0.0.1:55440/assoportail_test"`
  `export REDIS_URL="redis://127.0.0.1:56380/0"`
  `.venv/bin/python -m pytest tests -q -m "not accessibility"`
  → baseline **430 passed, 0 failed, 12 deselected** (la CI fait exactement
  `-m "not accessibility"` : les 12 tests a11y exigent un live server, skip in CI).
  NE JAMAIS lancer la suite sans `-m "not accessibility"` ni sans les exports :
  sans REDIS_URL, redis du hôte (authentifié) casse 7 tests celery/auth.
- Dump de référence : **attaché** (`ty-baseline-2026-12-04.txt`, 316 lignes).

## Gates de fin (toutes obligatoires, depuis la racine)

1. `ty check .` → **0 diagnostic** (errors ET warnings)
2. `./.venv/bin/ruff check .` → vert (ruff 0.9.0 pinné dans requirements-dev)
3. `./.venv/bin/ruff format --check .` → vert
4. Suite `./.venv/bin/python -m pytest tests -q -m "not accessibility"` →
   **vert, 430 passed** (relancée 2× — le run la lance, l'assistant relance
   indépendamment)

## Règle mère

**Zéro changement de comportement** sauf où un MD le documente explicitement.
Un diagnostic est soit (a) un typage à corriger (annotation, assert, cast,
 narrowing), soit (b) un invariant à vérifier (l'upstream garantit-il non-None ?) :
garanti → `assert X is not None  # <précédent court>` ; pas garanti → garde
minimale (retour/404/valeur par défaut cohérente) + **déclaration en déviation**.
Les ignores `ty: ignore[...]` sont réservés aux sites MD-3 — **aucun autre**.

## Décisions (MD)

- **MD-1 — Formes WTForms `X | None` (le gros du lot, app+tests)** :
  `form.<field>.data` est typé `X | None` mais validé non-None par les validators
  du formulaire au moment où le code y accède (`DataRequired`/`InputRequired`,
  ou usage après `form.validate_on_redirect()`/branche `validate`). Fix :
  `assert form.<field>.data is not None  # validator DataRequired` aux sites
  d'usage, OU extraction locale typée quand la valeur est réutilisée plusieurs
  fois. Idem pour les `.errors.append(...)` (les `form.X.errors` sont
  `tuple[()] | list[str]` pour ty : typer via la doc WTForms — `errors` est une
  liste mutable au runtime ; si le cast est impossible proprement, accès via
  une variable locale annotée `list[str]` — JAMAIS de changement du comportement
  du message d'erreur).
- **MD-2 — `db.session.get(Model, id)` → `Model | None`** : vérifier l'invariant
  upstream au site (404 levé juste avant via `first_or_404`/abort, FK garanti,
  `get_or_404`). Garanti → `assert X is not None  # 404 upstream` ; pas garanti
  → garde + 404 cohérente avec le pattern du blueprint + déviation.
- **MD-3 — `rowcount` sur `Result` (tombola.py:486) : `ty: ignore
  [missing-attribute]` + commentaire** (pattern SQLAlchemy 2.0 : `session.
  execute(update/delete)` retourne `CursorResult` qui a `rowcount`, stubs
  élargissent en `Result`). **C'est la seule catégorie autorisée à porter un
  ignore** (1 site).
- **MD-4 — Assignations aux colonnes modèles depuis WTForms/JSON
  (`invalid-assignment` ×46)** : la valeur vient de `form.X.data` (`str | None`)
  ou `request.form/json` (`Unknown`) vers une colonne typée (`CenterStatus`,
  `date`, `time`, `int`…). Fix par ordre de préférence : (1) la valeur est
  validée juste avant (validator Length/Optional/Select) → assert + commentaire ;
  (2) l'enum/columnType a un choix fermé → cast/`EnumType(...)` explicite ;
  (3) date/time depuis ISO → parsing explicite avec erreur 400 si invalide
  (dévier seulement si le parsing manquant est un vrai bug latent — sinon
  `assert` si le formulaire garantit le format). Zéro changement de valeur
  stockée.
- **MD-5 — `unsupported-base` ×48 (`type[_FSAModel]`)** : toutes les classes
  `app/models/*.py` héritent de `db.Model` (Flask-SQLAlchemy). C'est un
  **warning de stubs** (le Metaclass de FSA n'est pas compris par ty) — NE PAS
  toucher aux modèles. Fix : annotation de type au niveau de la classe
  impossible proprement → laisser le warning ? **NON** : les warnings comptent
  dans le compte 0. Fix autorisé : créer `app/models/_types.py` avec une
  déclaration `if TYPE_CHECKING:` d'un alias ou utiliser
  `# ty: ignore[unsupported-base]` **au cas par cas sur les lignes de classe**
  (48 sites, commentaire une ligne : `# Flask-SQLAlchemy Model metaclass, stubs
  ty incomplets`). C'est LA 2e exception aux ignores (documentée ici).
- **MD-6 — `incompatible-attribute-override` ×5 (Meta FlaskForm)** : les classes
  internes `class Meta: csrf = False` des FlaskForm — pattern WTForms standard.
  Fix : `class Meta(FlaskForm.Meta):  # type-consistent override` en héritant
  de la Meta du parent, ou `# ty: ignore[incompatible-attribute-override]` si
  l'héritage ne colle pas au stub. Essayer l'héritage d'abord (propre),
  l'ignore sinon (5 sites max, à documenter).
- **MD-7 — `invalid-type-form` ×3 (`MappedColumn` en type expr, machine.py
  L250/260, treasury.py L96)** : une variable est annotée avec
  `MappedColumn[Any]` au lieu du type Python réel — lire le code et corriger
  l'annotation (le type runtime de la valeur, pas de la colonne).
- **MD-8 — `Limiter(key_func=...)` (extensions.py L101)** : la signature attend
  `Callable[[], str]`, le code passe une async/unexpected-signature
  `effective_client_ip`. Lire la fonction : elle est sync, renvoie `str` mais
  avec un paramètre implicite ? Corriger l'annotation de la fonction (ou son
  wrapper) pour matcher `() -> str` — sans changer la logique d'IP.
- **MD-9 — `invalid-explicit-return` ×4 (centers ×2, events ×1, machines ×1)** :
  corriger l'annotation de retour OU le retour (lire chaque cas : endpoint
  qui retourne `render_template` str vs `redirect` Response — annoter au plus
  proche du vrai type).
- **MD-10 — Divers restant** : `unsupported-operator` ×2 (tombola : valeurs
  `None | int` — guard/assert selon l'invariant), `not-iterable` ×1 (machines
  L1447), `not-callable` ×1 (`app/__init__.py` L58 : `config_by_name` dict
  mal inféré — annotation du dict), `too-many-positional-arguments` ×1
  (mailer `MIMEBase.__init__` : signature stdlib stricte — utiliser les
  kwargs nommés), `deprecated` ×1 (scripts/portal.py `utcnow` →
  `datetime.now(UTC)`), `possibly-missing-submodule` ×1 (email_polling utils),
  `invalid-generator-return-type` ×2, `invalid-argument-type` restants
  (cerfa `PIL.Image.new` size tuple, helloasso params mapping,
  `send_push_notification`/`_build_ics_calendar`/`export_*_csv` types de
  paramètres) : corriger l'annotation ou le site d'appel, pas la logique.
- **MD-11 — migrations/env.py L14 (`fileConfig(str | None)`)** : extraire
  `config_file = ... or "..."` (chemin par défaut) avant l'appel.
  `migrations/versions/13fce828266e_...py:61` : `drop_constraint(None, ...)`
  — **bug latent réel dans le downgrade** ( Alembic auto-généré avec None) :
  lire la migration pour retrouver le nom du FK (`fk_mailing_recipients_center_id`
  ou similaire dans le upgrade) et corriger le downgrade avec le bon nom ;
  dévier = OUI mais c'est une correction de bug down-grade (documenter). NE
  PAS toucher le reste de la migration.
- **MD-12 — Tests (145)** : `missing-union-attribute` après `db.session.get` →
  assert ; `invalid-argument-type` sur helpers (`_render_convention_html`,
  `_ensure_center_breakdown_token`…) → les helpers attendent `Center`/`str`,
  passer les vraies instances/strings (ou typer les fakes) ; `list.append`
  avec `User | None` → assert. Zéro changement d'assert de comportement.

## Hors périmètre

- Aucun changement d'app au-delà des MD (pas de refacto, pas de feature).
- Les ignores `ty: ignore[...]` sont réservés aux MD-3 (1) et MD-5 (48, ligne
  de classe models) et éventuels MD-6 résiduels — chaque ignore a un
  commentaire. Tout autre usage = refus.
- `migrations/versions/*` : ne toucher QUE le `drop_constraint(None)` du
  downgrade 13fce828266e (MD-11) — jamais le reste.
- `tests/accessibility/` : ne pas toucher (12 tests a11y, skip CI, hors lot).
- Les specs antérieures et `specs/research/` restent hors périmètre.
- Aucune tâche réseau sortante.

## Abandon par point

Si un point casse un test existant d'une façon qui ne se résout pas proprement,
revenir au code d'origine **POUR CE POINT**, documenter pourquoi dans le rapport,
et continuer avec les autres. Le rapport final liste : nombre de diagnostics par
catégorie traitées, déviations (comportement) avec la justification, points
abandonnés, et le `ty check .` final.

## Rapport du lot

- Rapport du run : `specs/2026-12-04-ty-cleanup-report.md` (tally par catégorie,
  déviations justifiées, abandons, `ty check .` final).
