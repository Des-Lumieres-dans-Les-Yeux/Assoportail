# Rapport tranche T3 — Mécanique app (122 diagnostics) — 2026-12-08

Plan : `specs/2026-12-08-ty-plan.md` — tranche T3 (`app/**` hors `app/models/**`
et `app/audit.py`, réservés T4). Règles du lot : pas de git mutateur ;
sémantique d'exécution inchangée (les retypes contestables ont été vérifiés
par exécution) ; aucun `ty: ignore` sans justifiant empirique documenté ici.

## Résultat

- `ty check .` : **174 → 53** (avant mesuré au début du lot, après mesuré à
  la fin ; 52 restants = 50 `app/models/**` + 1 `app/audit.py` + 1 migration,
  soit exactement le lot T4 du plan — réconciliation T2 conservée).
- T3 : **122 → 1**. L'unique diagnostic T3 restant
  (`app/blueprints/api/routes.py:173`) est **différé** — conflit de
  comportement, voir « Déférés à T4 ».
- Dérive : **aucune**. Les 52 diagnostics hors T3 sont identiques
  byte-pour-byte (multiset fichier + ligne + règle + message, comparaison
  SARIF avant/après : `True`). `tests/**` : 0 diagnostic avant, 0 après.
- Ratchet : `specs/ty-baseline.txt` descend de 174 à **53** (entier seul).
- 27 fichiers touchés, +279/−84 lignes — uniquement `app/**` T3.
- 4 `ty: ignore` ajoutés (justifiants empiriques ci-dessous), 44 `assert`
  d'invariants, 22 `cast` no-op documentés.
- Suite unitaire : **469/469 verte** + 109 tests smoke/api verts (voir
  « Vérifications réelles »).

## Familles résolues (par règle, 122 sites)

### invalid-assignment (36)

Trois mécanismes selon la cible :

1. **Colonnes enum `StrEnum` + `values_callable`** (centers 693, machines 326,
   members 678/679, tasks 213/214/301) — MD-4(2) : `assert form.X.data is not
   None` + construction explicite `XStatus(form.X.data)`. Vérifié empirique :
   l'assert seul ne suffit pas (ty : `str` non assignable à un sous-type
   `StrEnum`, scratch `/tmp/opencode/t3/scratch_enum.py`) ; la construction
   explicite est propre et l'écriture DB est **identique** (membre et `.value`
   produisent la même valeur en base ; les comparaisons `==` sont identiques
   car `StrEnum`). Préédent en fichier : `tasks/routes.py` assignait déjà des
   membres (`TaskStatus.DONE`), et `source=TaskSource.MANUAL` au constructeur.
2. **Champs `str`/`int`/`Decimal` validés par le formulaire** (events 387/982,
   mailbox 359/360, treasury 175/176/180, social 192) — MD-1 : assert avec
   commentant le validateur (`DataRequired`, `SelectField` choices+default,
   `IntegerField`+`NumberRange`). Vérifié wtforms : après
   `validate_on_submit()`, un `SelectField` sans valeur soumise prend son
   défaut, une soumission vide ou un mauvais choix échoue la validation
   (donc `data` non-None ∈ choices au point d'usage) ; `IntegerField` vide →
   `validate=False`, absent → défaut.
3. **Bruit de stubs / élargissements** — `cast` no-op documenté : tasks
   215/217 (`coerce=int` sur les FK : `int | None`), members 683
   (`MultiCheckboxField` → `list[str]`), members 995 (`coerce` ignoré par les
   stubs `SelectField` → `int | None`), social 191 (`SelectMultipleField` →
   `list[str]`), events 983/984 (`TimeField` produit des `time` à l'exécution,
   le membre `datetime` du stub est du bruit), tombola 525 et mailing
   100/114/125 (annotations élargies `list` → `Sequence`, consommation en
   lecture seule vérifiée), treasury 142 (`list(tags)` — la relation consomme
   un itérable, copy sémantiquement nulle), tasks 174/220/255 (`.value` →
   membre, écriture DB identique).

### missing-union-attribute (35)

1. **`.errors.append(...)` après duplicate-check** (machines 254/263/302/313,
   members 594/666/911) — MD-1 : `errors` est un tuple avant `validate()` et
   **devient une liste** après (wtforms `core.py:215` `self.errors =
   list(self.process_errors)`, vérifié par exécution) ; les stubs élargissent
   vers `tuple[()] | list[Any]`. Le repli MD-1 « variable locale annotée
   `list[str]` » échoue chez ty (le membre `tuple[()]` n'est pas assignable,
   scratch vérifié) → `cast("list[str]", form.X.errors)` au point d'usage.
   Zéro changement du message d'erreur.
2. **Re-fetch `db.session.get(...)` après garde amont** (tasks/social 92/94/96
   post-garde ligne 41, tasks/mailing 104 post-garde 66-70, events 1070
   post-garde amont, centers 1642/1674/1675 post-FK non-nullable) — MD-12 :
   `assert X is not None` ; domaine d'échec identique (`AttributeError` →
   `AssertionError`, tous deux capturés par le même handler large ou aboutissant
   au même 500), même session → identity map.
3. **`request.view_args` dans les `key_func`** (centers 853/1581/1684,
   machines 1297/1342) — les 5 lambdas identiques sont remplacées par un
   helper module `_token_route_key()` par blueprint avec
   `assert request.view_args is not None` : le routage est résolu avant que
   flask-limiter n'appelle `key_func`, `view_args` est donc toujours peuplé
   sur les paths atteignables (les 5 routes portent `<token>` dans leur
   règle) — zéro changement de comportement, `.get('token', '')` conservé.
4. **Forms `X | None` validés** (events 342/388 `DateTimeLocalField`
   `DataRequired`, meetings 93/126 idem, machines 479 `DateField`
   `DataRequired`, events 1692/1697 après garde du token bénévole) — MD-1/
   MD-12 : assert. Les `.replace(tzinfo=UTC)` sont **inchangés** (aucune
   sémantique tz touchée en T3).

### invalid-argument-type (28 absorbés, 1 différé) + not-iterable (1)

1. **`_event_to_out(Event | None)`** (api 277/770) — MD-12 : assert après
   re-fetch (événement fraîchement créé/committé ; garde 404 en début de
   route pour 770).
2. **`current_user` sous `@login_required`** (events 826/841, auth 473) —
   `cast("User", current_user)` : le décorateur garantit un utilisateur
   authentifié ; cast = zéro changement d'exécution (pas d'`isinstance`
   ajouté, convention la plus fidèle à la mère-règle).
3. **`form.type.data` / `contact.email` / `doc_type`** (documents 154/190,
   centers 1252/1541) — MD-1 : `SelectField` choices+default vérifié ;
   `contacts_with_email` filtré `if c.email` à la construction (assert dans
   le `try` pour préserver le domaine d'échec).
4. **`hmac.new(key, ...)` avec `current_app.secret_key`** (extensions 41,
   centers 1283) — `assert key is not None` : `Config.SECRET_KEY` a toujours
   une valeur `str` par défaut (`app/config.py`), vérifié.
5. **Séquences** (centers 128, machines 135, members 367) — paramètres
   `export_*_csv` élargis `list[Any]` → `Sequence[Any]` dans
   `app/services/csv_io.py` (corps en itération seule, vérifié) ;
   events 1263 : `_build_ics_calendar(events: Sequence)` (corps itérateur
   seul, l'autre appelant passe une liste, compatible).
6. **`dict` d'entrée HX** (events 272/274/276) — annotation
   `entry: dict[str, int | str]` (forme des listes `present/maybe/absent`).
7. **`_load_event_for_volunteer`** (events 1446, invalid-explicit-return
   compté aussi plus bas) — MD-9 : assert dans le helper, signature `-> Event`
   conservée.
8. **`form.volunteer_ids.data`** (machines 1447 — règle `not-iterable`) —
   `cast("list[int]", ...)` : `SelectMultipleField(coerce=int)` donne `[]`
   (jamais None/str) à l'exécution, vérifié wtforms.
9. **`timedelta(days=expires_days)`** (members 995) — `cast("int | None")`
   documentant le `coerce` réel du `SelectField`.
10. **`send_push_notification(user_ids=[task.assigned_to_id])`** (tasks 533)
    — `cast("list[int]", ...)` : `assigned_to_id` peut être None, mais
    `user_id.in_([None])` ne matche aucune souscription (comparaison à NULL)
    → no-op aujourd'hui, conservé tel quel.
11. **api 173** — **différé** (voir ci-dessous).

### missing-attribute (6)

- image_processor 86/92 : `Image.LANCZOS` → `Image.Resampling.LANCZOS`
  (même valeur `1`, vérifié ; l'ancien alias est retiré des stubs Pillow).
- 4 ignores : extensions 165→170 et rowcount (voir section ignores).

### incompatible-attribute-override (5) — MD-6

events/forms 208/225, machines/forms 191/215, social/forms 83 :
`class Meta:` → `class Meta(FlaskForm.Meta):` (avec `csrf = False` inchangé).
Vérifications empiriques :

- ty : 0 diagnostic sur le scratch des deux motifs, l'ancien motif le
  reproduit exactement (`/tmp/opencode/t3/scratch_md6.py`).
- runtime : `csrf` reste `False` ; `csrf_class` (`_FlaskFormCSRF`) et
  `wrap_formdata` sont atteignables **dans les deux cas** — la métaclass
  wtforms (`form.py:202-209`) fusionne déjà au démarrage tous les `Meta` de
  la MRO dans `_wtforms_meta`. La sous-classe ne change donc rien
  sémantiquement, elle ne fait que expliciter l'héritage que wtforms
  effectuait déjà.

### invalid-explicit-return (4)

centers 1127/1135, machines 1192 : `assert center.X_token is not None` avant
`return` (token généré par `secrets.token_urlsafe(32)`, jamais vide ; ty ne
narrowit pas l'assignation conditionnelle de l'attribut). events 1446 : MD-9
(assert dans le helper, compté ci-dessus).

### unsupported-operator (2) — tombola 242/267

`assert rmin is not None and rmax is not None` après
`validate_on_submit()` : `NumberRange`/`IntegerField` rejettent None et les
non-int (wtforms vérifié) — les 280/281 (assignations `range_min/range_max`)
sont couvertes par le même assert.

### trop-many-positional-arguments (1) — mailer 419 : bug réel, voir déviation

### not-callable (1) — `app/__init__.py:79`

`hasattr` + appel direct était typé `object` non-callable par ty. Remplacé
par `validator = getattr(config_obj, "_validate", None)` + `if validator is
not None: validator()` — sémantique `hasattr` d'origine préservée (ty évalue
`getattr` avec défaut comme `Any | None`, constat T2).

### possibly-missing-submodule (1) — email_polling 107

`import email as email_lib` + `email_lib.utils.parsedate_to_datetime` →
`from email.utils import parsedate_to_datetime` + appel direct (le sous-module
n'était pas importé explicitement ; import direct plutôt que
`import email.utils` pour éviter F401 ruff).

## Diagnostics absorbés par fichier

| Fichier | Avant | Après | Notes |
|---|---|---|---|
| `app/__init__.py` | 1 | 0 | getattr validator |
| `app/extensions.py` | 3 | 0 | 1 ignore + assert + `_limiter_key` |
| `app/blueprints/api/routes.py` | 3 | 1 | **173 différé** |
| `app/blueprints/auth/routes.py` | 3 | 0 | 2 ignores rowcount + cast |
| `app/blueprints/centers/routes.py` | 13 | 0 | helper `_token_route_key`, asserts, enum |
| `app/blueprints/documents/routes.py` | 5 | 0 | asserts + index `_ALLOWED_EXTENSIONS` |
| `app/blueprints/events/forms.py` | 2 | 0 | MD-6 |
| `app/blueprints/events/routes.py` | 16 | 0 | asserts, casts, Sequence, MD-9 |
| `app/blueprints/machines/forms.py` | 2 | 0 | MD-6 |
| `app/blueprints/machines/routes.py` | 11 | 0 | errors cast, enum, helper, casts |
| `app/blueprints/mailbox/routes.py` | 2 | 0 | asserts |
| `app/blueprints/mailing/routes.py` | 3 | 0 | Sequence |
| `app/blueprints/meetings/routes.py` | 2 | 0 | asserts DataRequired |
| `app/blueprints/members/routes.py` | 8 | 0 | errors cast, enums, casts coerce |
| `app/blueprints/social/forms.py` | 1 | 0 | MD-6 |
| `app/blueprints/social/routes.py` | 2 | 0 | cast + assert |
| `app/blueprints/tasks/routes.py` | 10 | 0 | enums, casts, MD-4 |
| `app/blueprints/tombola/routes.py` | 7 | 0 | asserts, 1 ignore, Sequence |
| `app/blueprints/treasury/routes.py` | 4 | 0 | asserts + `list(tags)` |
| `app/services/cerfa.py` | 2 | 0 | casts getbbox |
| `app/services/csv_io.py` | 0 | 0 | 3 signatures `Sequence[Any]` (absorbe 3 diag d'appelants) |
| `app/services/helloasso.py` | 1 | 0 | annotation `params` |
| `app/services/image_processor.py` | 2 | 0 | `Resampling.LANCZOS` |
| `app/services/mailer.py` | 1 | 0 | **bug corrigé** (kwargs) |
| `app/tasks/email_polling.py` | 1 | 0 | import direct |
| `app/tasks/mailing.py` | 1 | 0 | assert MD-12 |
| `app/tasks/social.py` | 16 | 0 | 5 asserts MD-12 |
| **Total** | **122** (+52 T4) | **1** (+52 T4) | |

## Exceptions / décisions non-ignore (sémantique préservée)

1. **MD-8 — valeur de repli du `key_func` du limiter** (extensions 250) :
   `effective_client_ip` renvoie `str | None` (stub) ; au lieu d'un repli
   non-vrai, `_limiter_key()` renvoie `effective_client_ip() or ""`. Vérifié
   dans la source flask-limiter (`_extension.py`) : un résultat falsy déclenche
   « Skipping limit… Empty value found in parameters » et le comptage est
   sauté — **le même chemin** que `None` aujourd'hui. Un repli non vide
   (ex. `"unknown"`) partagerait un bucket entre tous les clients sans IP →
   changement de comportement rejeté.
2. **`documents/routes.py:530`** : `_ALLOWED_EXTENSIONS.get(ext)` →
   `[ext]`. `ext` est validé présent dans le dict plus haut (garde + redirect)
   ; l'index est identique au comportement (le défaut `.get` n'est jamais
   atteint) et supprime le membre `None` qui empêchait ty de restreindre
   `detected_mime` via le guard `!=` — aligne la route sur le motif déjà
   utilisé en route 138.
3. **`treasury/routes.py:142`** : `transaction.tags = list(tags)` — la
   relation SQLAlchemy consomme un itérable ; la liste est sémantiquement
   identique.
4. **`tasks/routes.py:533`** : voir famille invalid-argument-type n°10 —
   le cast documente un no-op (`in_([None])`), pas une garantie.
5. **Casts `current_user`** : choisis plutôt que `isinstance` pour ne pas
   ajouter de branche d'exécution sous décorateur (mère-règle : zéro
   changement ; le domaine d'échec théorique est inchangé car le cas est
   impossible sous `@login_required`).

## Déviation — bug réel corrigé (mailer)

`app/services/mailer.py:419` (diagnostic `too-many-positional-arguments`) :
`MIMEBase(main_type, sub_type, {"Name": safe_filename})` passait un dict
positionnel alors que la signature stdlib est
`(_maintype, _subtype, *, policy=None, **_params)`. **Vérifié par exécution :
`TypeError: takes 3 positional arguments but 4 were given`** — toute pièce
jointe non-`application/*` (ex. `.txt`, guessé `text/plain`) faisait **planter
l'envoi d'email** avant d'atteindre la pièce. Corrigé en kwargs nommés
`MIMEBase(main_type, sub_type, Name=safe_filename)` (vérifié : produit
`text/plain; Name="rapport.txt"`), cohérent avec la branche
`MIMEApplication(..., Name=...)` juste en dessous. C'est la seule déviation
« crash → chemin correct » du lot, conforme à l'intention du code original et
pré-approuvée par MD-10 (« utiliser les kwargs nommés »).

## `ty: ignore` retenus (4 — chaque justifiant empirique)

1. **`app/extensions.py:170`** — `current_app._get_current_object()`
   (`missing-attribute`) : les stubs Flask typent `current_app` comme `Flask`
   (qui n'a pas cet attribut), alors qu'à l'exécution c'est un `LocalProxy`.
   Vérifié : `hasattr(LocalProxy, "_get_current_object")` → `True` et l'appel
   dans un contexte applicatif renvoie bien l'instance `Flask`. Attribut
   émis par flask_login (`user_loaded_from_cookie.send(...)`), non modifiable
   côté appelant.
2. **`app/blueprints/tombola/routes.py:492`** — `result.rowcount`
   (`missing-attribute`) : catégorie MD-3. `db.session.execute(DELETE…)`
   renvoie un `CursorResult` qui possède `rowcount` à l'exécution ; les stubs
   SQLAlchemy élargissent vers `Result` (sans `rowcount`).
3. **`app/blueprints/auth/routes.py:601`** — idem (2/3), `db.update(User)…`.
4. **`app/blueprints/auth/routes.py:745`** — idem (3/3), `db.update(User)…`.

Note : MD-3 était rédigé « (1 site) » quand seule l'existence de
`tombola:486` était connue ; la catégorie (rowcount sur `Result` élargi par
les stubs) couvre désormais 3 sites du même root cause. Proposition : mettre
à jour le compteurs MD-3 en T4 (le mécanisme et le justifiant sont
identiques).

## Déférés à T4 (batch taggué)

1. **`app/blueprints/api/routes.py:173`** — `EventOut.created_by_id: int`
   (`app/blueprints/api/schemas.py:94`) contre `Event.created_by_id:
   Mapped[int | None]` (FK nullable, `ondelete="SET NULL"`,
   `app/models/event.py:83`). **Bug larvé** : la suppression d'un utilisateur
   créateur met la FK à NULL → `EventOut(...)` lève `ValidationError`
   (pydantic `int` refuse None, vérifié) → 500 sur GET/PUT de l'événement.
   Le correctif propre est `created_by_id: int | None = None` dans le
   schéma — **changement de contrat d'API** (500 → 200 avec `null`), donc
   conflit avec la mère-règle « zéro changement de comportement » : différé
   plutôt que « half-fixé » par un cast masquant le None. Decision T4 :
   passer le champ en `int | None` (+ test) ou garantir la non-nullableité en
   amont.
2. **`app/models/task.py:118`** (périmètre T4 `models/**`) —
   `due_date: Mapped[datetime | None]` sur une colonne `Date` : à
   l'exécution la colonne stocke des `date` et wtforms `DateField` produit des
   `date`. Incohérence d'annotation à corriger en T4
   (`Mapped[date | None]`). Le site d'appel T3 (`tasks/routes.py:226`) porte
   un cast no-op documenté en attendant.
3. **Les 52 restants** — 50 `app/models/**` + 1 `app/audit.py` + 1 migration
   (`drop_constraint(None)`, déjà taggué T4/MD-11 par le rapport T2) :
   périmètre T4, intouchés, byte-identiques.

## Vérifications réelles

- **ty avant/après** : `unset VIRTUAL_ENV; ty check .` → `Found 174
  diagnostics` avant (SARIF capturé `/tmp/opencode/t3/avant.sarif`), `Found
  53 diagnostics` après (`/tmp/opencode/t3/apres.sarif`).
- **Dérive** : comparaison SARIF avant/après — multiset (fichier, ligne,
  règle, message) des 52 diagnostics hors T3 : **identique (`True`)** ;
  `tests/**` : 0 diagnostic dans les deux états. Le seul T3 restant est
  `api/routes.py:173` (différé, justifié).
- **Ruff** : `ruff check` + `ruff format --check` sur les 27 fichiers
  touchés → **All checks passed** (après correction I001 sur
  `events/routes.py` et E501 ×2 sur `members/routes.py`, puis reformat
  `extensions.py` validé — le format initial aurait déplacé le commentaire
  d'ignore hors de la ligne ciblée ; repositionné et revérifié ty + ruff).
- **Suite unitaire** : `TEST_DATABASE_URL=… REDIS_URL=… pytest tests/unit -q
  -m "not accessibility"` → **469 passed in 233.39s** — exactement le même
  compte que le run de référence pré-édition (469 passed in 237.30s), aucune
  régression.
- **Tests d'intégration touchés** : `pytest tests/smoke
  tests/test_api.py tests/test_api_management.py tests/test_api_tokens.py -q`
  (mêmes exports) → **109 passed in 44.98s** — couvre les routes blueprint
  (smoke) et `api/routes.py` (asserts 277/770, schémas EventOut).
- **Vérifications empiriques** (toutes exécutées dans le venv du projet) :
  Pillow `getbbox` renvoie des `int` (stub `float`) et `Image.new` refuse les
  floats ; `Image.LANCZOS == Resampling.LANCZOS == 1` ; `MIMEBase` 3
  positionnels → `TypeError`, kwargs → OK ; wtforms `errors` tuple→liste après
  `validate()` (core.py:215) ; `SelectField` (défaut/choix fermés/None →
  validate=False), `IntegerField` (vide → invalide, absent → défaut),
  `SelectMultipleField(coerce=int)` → `[]` à vide, `NumberRange`/`IntegerField`
  rejettent None, `TimeField`→`time`, `DateField`→`date` ; métaclass wtforms
  fusionne les `Meta` de la MRO (form.py:202-209) ; flask-limiter saute les
  clés falsy ; `Config.SECRET_KEY` str par défaut ; enums `StrEnum` +
  `values_callable` (écriture DB membre ≡ `.value`) ; pydantic `int` ← None →
  `ValidationError` ; `in_([None])` → aucune ligne.

## Ratchet

`specs/ty-baseline.txt` : `174` → `53` (entier seul, format conservé).

## Ce que cette tranche n'a pas fait

- Pas touché `app/models/**`, `app/audit.py`, `migrations/**` (T4).
- Pas corrigé `api/routes.py:173` (conflit de comportement — différé taggué).
- Pas corrigé l'annotation `Mapped[datetime | None]` de
  `app/models/task.py:118` (périmètre T4 — constat transmis).
- Aucun commit (règle du lot) ; modifications laissées dans l'arbre de
  travail pour review du diff + `scripts/review.py record`.