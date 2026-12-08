# Rapport tranche T2 — Mécanique tests (149 diagnostics) — 2026-12-08

Plan : `specs/2026-12-08-ty-plan.md` (D7 approuvé 2026-12-08) — tranche T2.
Règles du lot : pas de git mutateur ; sémantique des tests inchangée ; aucune
correction hors `tests/unit/**` (app/ et modules T3/T4 intouchés) ; ignores
`ty:` documentés avec justifiant empirique ci-dessous.

## Résultat

- `ty check .` : **323 → 174** (avant mesuré au début du lot, après mesuré
  deux fois : 174, 174).
- `tests/unit/**` : **149 → 0** diagnostics (missing-union-attribute 124,
  invalid-assignment 11, invalid-argument-type 11, missing-attribute 3).
- Dérive : **aucune**. L'ensemble des 174 diagnostics restants
  (fichier, règle, message) est identique byte-pour-byte à l'inventaire
  d'avant, hors `tests/unit/**` (vérifié par comparaison des sorties SARIF
  avant/après). 174 = T3 (122) + T4 (52) du plan, exactement. Réconciliation
  par règle avec le tableau du plan : unsupported-base 48 = 47 (modèles, T4)
  + 1 (audit.py, T4) ; invalid-argument-type 31 = 30 (T3) + 1 (migration
  `drop_constraint(None)`, T4/MD-11) ; les autres comptes correspondent tels
  quels.
- Ratchet : `specs/ty-baseline.txt` descend de 323 à **174** (entier seul).
- 15 fichiers touchés, +116/−6 lignes, uniquement des tests.

## Familles résolues

### 1. missing-union-attribute (124) — narrowing par assert (MD-12)

Motif unique : `X = db.session.get(Modèle, id)` (ou `scalars(...).first()`)
renvoie `X | None`, puis accès attribut direct sans narrowing. Correction :
`assert X is not None` immédiatement après la récupération — motif déjà présent
dans le code existant (ex. `test_installation_requests.py` « assert center is
not None », `test_email_rules.py` « assert task is not None »,
`test_new_features.py` « assert vol is not None »). Sémantique : sur un test
qui passe, l'assert est un no-op (l'objet est nécessairement non-None puisque
l'attribut suivant était accédé sans crash) ; sur un test qui casse, l'échec
passe d'`AttributeError` à `AssertionError` — même domaine d'échec.

Sites à doubles asserts nécessités : `e.cashbox` (Event | None puis CashBox | None)
dans les tests cashbox de `test_events.py` — deux asserts (`e`, puis
`e.cashbox`) ; le narrowing du chemin d'attribut par ty prouvé empiriquement
(existant `assert e.cashbox is not None` ligne 354 : les lignes 355-356 ne
signalent que la base `Event | None`, pas `opening_amount`).

Cas `Unknown | None` (stubs Flask-SQLAlchemy incomplets) :
`test_mailing_tasks.py` recipient, `test_new_features.py` vol ×2 — l'assert
restreint le type vers `Unknown`, accès attribut toléré par ty. Résolu.

### 2. invalid-assignment (11) — 10 asserts + 1 ignore documenté

- 10 sites : assignment sur `X | None` (ex. `user.must_change_password =
  False`, `center.latitude = ...`, `machine.status = ...`,
  `campaign.scheduled_at = ...`) → `assert X is not None` avant l'assignment.
- 1 site : `test_auth_lot1.py` `_stale_session_cookie` — monkey-patch
  `time.time = lambda: ...`. Voir « ignores retenus » n°4.

### 3. invalid-argument-type (11) — narrowing aux frontières d'appel

- 4 sites `test_centers.py` : helpers app `_render_convention_html`,
  `_render_affiche_html`, `_ensure_center_breakdown_token` attendent `Center`,
  reçoivent `Center | None` (dont `_center_with_convention_data` qui retourne
  `Center | None` — helper app, T3, donc narrowing côté test après l'appel,
  pas de correction du helper).
- 4 sites `list.append` avec `User | None` / `Task | None`
  (`test_event_indicators.py`, `test_events.py`, `test_meetings.py` ×2) →
  assert sur l'élément.
- `test_installation_requests.py` `_captcha_data` : `hmac.new(key, ...)` avec
  `key: bytes | None` après le branche `isinstance(key, str)` →
  `assert key is not None` (secret_key toujours posé par l'app de test).
- `test_auth_lot1.py` `sorted(getattr(r, "status_code", None) ...)` : voir
  « décisions non-ignore » n°2.
- `test_auth_lot1.py` `int(r.get(...))` redis : voir « décisions non-ignore »
  n°3.

### 4. missing-attribute (3) — ignores documentés (faux positifs ty)

Voir « ignores retenus » n°1 à 3. Famille (c) du plan, lignes explicitement
citées au plan : « tests/unit/test_auth_lot1.py:734,942,945 — attributs
manganésés _Limiter__* et interne Flask SessionInterface que ty ne modélise
pas ».

## Diagnostics absorbés par fichier

| Fichier | Nb | Nature |
|---|---|---|
| test_auth.py | 2 | asserts ×2 |
| test_auth_lot1.py | 6 | 3 ignores missing-attribute, 1 ignore invalid-assignment, boucle+assert (sorted), variable+assert (redis) |
| test_centers.py | 17 | asserts ×9, dont 1 après appel helper app |
| test_email_rules.py | 4 | asserts ×4 |
| test_event_indicators.py | 15 | asserts ×6 (event/member/bureau ×2 tests) |
| test_events.py | 27 | asserts ×15 (dont doubles e+e.cashbox ×4) |
| test_installation_requests.py | 7 | asserts ×3 (key, req ×2), isinstance payload |
| test_machines.py | 13 | asserts ×12 |
| test_mailing.py | 9 | asserts ×5 |
| test_mailing_tasks.py | 7 | asserts ×5, dont 1 issu de l'extraction du get inline |
| test_meetings.py | 10 | asserts ×10 (dont task ×2, re-get ×1) |
| test_members.py | 6 | asserts ×5 |
| test_new_features.py | 11 | asserts ×10 |
| test_tasks.py | 12 | asserts ×8 |
| test_treasury.py | 3 | assert ×1 |

Aucune famille ambiguë : les 149 diagnostics T2 sont résolus, rien n'est
repoussé à T3/T4. (Les 174 restants sont intégralement hors tests/unit et
correspondent au découpage T3/T4 du plan.)

Note : un assert unique couvre plusieurs diagnostics lorsque la même variable
est accédée à plusieurs endroits (chaque accès est diagnostiqué séparément) ;
d'où 97 asserts insérés pour 149 diagnostics.

## Exceptions / décisions non-ignore (sémantique préservée)

1. **`test_installation_requests.py` — `if payload:` → `if
   isinstance(payload, bytes):`** (diagnostic missing-union-attribute sur
   `payload.decode` où ty voit un union incluant `Message`). Justifiant :
   source CPython du venv lue (`inspect.getsource(Message.get_payload)`) —
   pour `decode=True`, le retour est `None` si multipart, sinon le payload
   décodé en `bytes` ; le membre `Message` de l'union ty est inaccessible via
   cette forme d'appel. `b""` (cas où `if payload:` sautait et
   `isinstance` décode) décode en `""` → `full_text` inchangé. Sémantique
   identique sur tous les chemins atteignables.

2. **`test_auth_lot1.py` — `sorted(générateur)` → boucle avec assert
   élément par élément + `codes.sort()`**. Justifiant empirique : ty évalue
   `getattr(obj, "littéral", défaut)` en `Any | None` **même quand l'attribut
   est statiquement connu** (scratch : annotation `dict[str, R]` avec
   `status_code: int` ne suffit pas) ; la boucle avec `assert code is not
   None` restreint le type vers `Any` et passe (scratch vérifié). Sémantique : un `None`
   dans la liste aurait de toute façon fait échouer `sorted` (TypeError,
   comparaisons None/int impossibles) puis l'assert `codes == [200, 302]` ;
   l'assert éléments fait échouer le test au même endroit avec un message
   plus clair. Domaine d'échec des tests passants inchangé.

3. **`test_auth_lot1.py` — fusion des deux `r.get(f"login_fail_ip:{ip_x}")`**
   (assert non-None puis `int(...)`) en une récupération `fail_count` +
   assert + `int(fail_count)`. Justifiant : GET redis idempotent dans un test
   séquentiel, même valeur lue ; les deux propriétés vérifiées (non-None,
   ≥ 20) sont conservées à l'identique. L'assert initial portait sur un
   second appel redis que ty ne pouvait pas recouper avec le premier.

4. **`test_mailing_tasks.py` — extraction du `db.session.get(...)` inline**
   (assert direct sur `.status`) en variable `current` + assert. Même
   propriété vérifiée, narrowing possible.

## `ty: ignore` retenus (4 — chaque justifiant empirique)

Règle mère 2026-12-04 : ignores réservés à MD-3/MD-5/MD-6 résiduel. Le plan
D7 (2026-12-08) ouvre pour T2 : « missing-attribute 3 (internes
Flask/Limiter manganésés — MD-12 ou ignore documenté au cas par cas) », et
les règles du lot exigent de documenter chaque ignore retenu. Les n°1-3 sont
pré-approuvés par le plan (famille (c), lignes citées) ; le n°4 est un ajout
documenté ici, justifié empiriquement, seule forme satisfaisant ruff **et** ty.

Syntaxe validée au préalable sur scratches isolés : `# ty: ignore[règle]` en
commentaire au-dessus de la ligne diagnostiquée supprime bien le diagnostic
(témoin sans commentaire toujours signalé — vérifié).

1. **`test_auth_lot1.py` `_stale_session_cookie` —
   `ty: ignore[missing-attribute]`** sur
   `app.session_interface.get_signing_serializer(app)`.
   Justifiant empirique : `hasattr(app.session_interface,
   "get_signing_serializer")` → **True** au runtime du venv (classe
   `SecureCookieSessionInterface`, méthode de l'API publique Flask) ; les
   stubs ty ne la modélisent pas. Famille (c) du plan, ligne 734 citée
   explicitement.

2. **`test_auth_lot1.py` TestLimiterResilience (finally) —
   `ty: ignore[missing-attribute]`** sur
   `LimiterClass._Limiter__inject_headers`.
   Justifiant empirique : `hasattr(Limiter, "_Limiter__inject_headers")` →
   **True** (signature runtime : `(self, response: Response) -> Response`) ;
   attribut manganésé privé de Flask-Limiter absent des stubs. Le test
   manipule volontairement les internes du Limiter (test de résilience) —
   aucun narrowing possible. Plan famille (c), ligne 942 citée.

3. **`test_auth_lot1.py` TestLimiterResilience (finally) —
   `ty: ignore[missing-attribute]`** sur
   `limiter._Limiter__release_context`.
   Justifiant : `hasattr(Limiter, "_Limiter__release_context")` → **True** ;
   même famille que n°2. Plan famille (c), ligne 945 citée.

4. **`test_auth_lot1.py` `_stale_session_cookie` —
   `ty: ignore[invalid-assignment]`** sur
   `time.time = lambda: real_time() - age_seconds`.
   Justifiant empirique (scratches ty isolés) : ty rejette **tout** callable
   défini en Python assigné à un attribut builtin de module, même au type
   strictement identique (`def t() -> float` assigné à `time.time` → rejeté ;
   `time.time = lambda: ...` → rejeté avec « `() -> float` not assignable to
   `def time() -> float` ») ; la réaffectation du même objet builtin passe.
   C'est une limite du modèle ty sur les builtins, pas une erreur de type :
   le lambda est bien `() -> float`. Alternatives écartées :
   - `setattr(time, "time", ...)` : propre côté ty mais **B010 ruff**
     (interdit setattr avec attribut constant) — deadlock entre les deux
     checkers, deux `# noqa: B010` nécessaires ;
   - fixture pytest `monkeypatch` : le patch survivrait jusqu'à la fin du
     test au lieu du `finally` d'origine — changement de sémantique
     (l'horloge décalée impacterait les requêtes suivantes du test, dont la
     validation de session précisément) ; rejeté ;
   - `cast(Any, ...)` : mensonge de type déguisé, pire qu'un ignore documenté.
   L'ignore porte un commentaire in situ (deux lignes) expliquant la limite.
   La restauration `finally: time.time = real_time` est inchangée (non
   signalée par ty : réaffectation du même objet builtin).

## Vérifications réelles

À compléter avec les sorties des suites (pré-édition en cours au moment de
la rédaction de cette section, post-édition ensuite).

- [x] `pytest tests/unit -q -m "not accessibility"` avec exports D3 — AVANT
      édition (baseline verte) : **469 passed in 246.09s** (lancée avant les
      éditions, modules importés au collect — reflète l'état d'avant).
- [x] `pytest tests/unit -q -m "not accessibility"` avec exports D3 — APRÈS
      édition : **469 passed in 228.92s** (EXIT=0) — même compte que la
      baseline pré-édition, tests cibles verts, sémantique inchangée.
- [x] `ruff check` + `ruff format --check` sur les 15 fichiers touchés :
      **All checks passed! / 15 files already formatted** (après le fix B010).
- [x] `ty check .` : avant **323** (conforme baseline), après **174** ;
      tests/unit **0** résiduel ; 0 dérive — ensemble (fichier, règle,
      message) des 174 restants identique à l'avant hors tests/unit (comparaison
      SARIF avant/après : `True`).
- [x] `specs/ty-baseline.txt` : 323 → 174.

## Ratchet

`specs/ty-baseline.txt` : **174** (plafond commun, ne descend que). Aucun
diagnostic T2 résolu ne peut réapparaître silencieusement : tout retour dans
`tests/unit/**` ferait remonter le total au-dessus de 174 (sauf compensation
exacte par une disparition ailleurs — les tranches T3/T4 ne font que
descendre, et T5 bascule le gate en bloquant à 0).

## Ce que cette tranche n'a pas fait

- Aucun fichier hors `tests/unit/**` touché (app/, migrations/, conftest,
  accessibility : intouchés — vérifié par `git status` : 15 fichiers `M`,
  tous sous tests/unit).
- Aucun commit (règle du lot).
- Pas de `type: ignore` global ni de suppression de règle ty : 4 ignores
  ciblés par règle et par ligne, commentés, justifiés ci-dessus.
