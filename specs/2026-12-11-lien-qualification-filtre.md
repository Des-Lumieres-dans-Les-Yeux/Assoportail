# Lien « Qualification HelloAsso » sur la page Membres + correctif du filtre de recherche

Date : 2026-12-11 — statut : prête pour implémentation
Source : demande user directe (2026-12-11), deux points.

## Micro-décisions (réversibles par l'user)

- MD-1 : libellé exact « Qualification HelloAsso » (identique au bouton de la page Réglages).
- MD-2 : pas de badge compteur d'items en attente sur le bouton (périmètre minimal ; le compte est visible dans le panel).
- MD-3 : placement du bouton juste après « Soutiens » (regroupement des entrées HelloAsso), avant « RGPD ».
- MD-4 : correctif R2 au niveau du mécanisme (inline `display` en `!important`) plutôt que de retirer `d-flex` du `<label>` — le layout en dépend (radio + badge `ms-auto`). Forme voisine contrôlée : la liste des événements (items sans utilitaire de display sur l'item lui-même) garde son comportement.

## Contexte

1. **Lien manquant** (user : « directement depuis la page membres, je devrais avoir un lien pour cela ») :
   le panel `/members/helloasso/qualification` (RBAC R7, déployé en prod — code `5f7481b`, alembic `0053`)
   n'est atteignable aujourd'hui que via Soutiens → Réglages HelloAsso → Qualification
   (`app/blueprints/members/templates/members/soutiens.html:9`,
   `app/blueprints/members/templates/members/helloasso_settings.html:9-11`).
   Un lien direct doit exister sur la page liste des membres.
2. **Filtre de recherche inopérant** (user, capture : « le filtre de recherche ne cherche pas ») :
   dans le panel de qualification, la saisie « Filtrer par nom, prénom ou email… »
   (`app/blueprints/members/templates/members/helloasso_qualification.html:99-101`,
   `data-list-filter="qualification-users"`) ne masque aucun item — taper une requête
   (ex. « yves ») laisse la liste complète affichée.

## Cause racine vérifiée (point 2)

- Mécanisme : `app/static/js/app.js:229-252` — `apply()` masque les items non correspondants
  par `item.style.display = match ? '' : 'none'` (style inline SANS `!important`).
- Les items de la liste de qualification sont des
  `<label class="list-group-item d-flex gap-2 …">`
  (`helloasso_qualification.html:103-117`) — l'utilitaire de display `d-flex` est porté
  par l'item lui-même.
- Bootstrap 5.3.3 (`app/templates/base.html:18`) définit `.d-flex { display: flex !important }` :
  une déclaration `!important` d'une feuille de style auteur l'emporte sur un style inline
  non-important → `style.display='none'` inline est écrasé, l'item ne se masque jamais.
- Contrôle de la forme voisine : la liste des événements
  (`app/blueprints/events/templates/events/list.html:52-53`) porte ses items en
  `<li class="list-group-item">` SANS utilitaire de display sur l'item (le `d-flex` y est
  sur un `<div>` interne) → ce filtre fonctionne. Le panel de qualification est le seul
  endroit où l'item lui-même porte un utilitaire de display : première manifestation du bug.

## Exigences

- **R1** — bouton « Qualification HelloAsso » sur la page liste des membres
  (`app/blueprints/members/templates/members/list.html`, rangée d'actions :9-37),
  après le bouton « Soutiens » (:14-17) :
  `<a href="{{ url_for('members.helloasso_qualification') }}" class="btn btn-outline-secondary btn-sm"><i class="bi bi-check2-square me-1" aria-hidden="true"></i>Qualification HelloAsso</a>`
  — mêmes classes et même icône que le bouton « Qualification HelloAsso » de la page
  Réglages (`helloasso_settings.html:9-11`), même pattern que le bouton « Soutiens ».
- **R2** — correctif du mécanisme de filtre dans `app/static/js/app.js` (`apply()`, ~:239-251) :
  masquer par `item.style.setProperty('display', 'none', 'important')`, afficher par
  `item.style.removeProperty('display')` (restaure le display porté par les classes) ;
  même mécanisme pour l'élément `empty` (`data-list-filter-empty`). Aucune autre modification
  du mécanisme (normalisation `norm`, appariement `indexOf`, écoute `input`, appel initial) :
  le comportement sur la liste des événements doit rester identique.
- **R3** — test de R1 dans `tests/unit/test_helloasso_p2b2_ui.py`, classe `TestEntryPoint`,
  après `test_member_list_links_to_soutiens` (:488-493) :
  `test_member_list_links_to_qualification` — `bureau_client.get("/members/")` → 200,
  le corps contient `href="/members/helloasso/qualification"` et « Qualification HelloAsso ».
- **Vérification de R2** — pas d'infra de tests JS dans le repo (pas de `package.json`/jest) :
  vérification empirique par l'assistant AVANT commit, sur instance isolée (base jetable,
  utilisateur bureau seedé + membres dont un « Yves Test »), au navigateur : page Membres →
  bouton présent → panel → saisie d'une requête → la liste se filtre ; vidage du champ →
  liste complète restaurée. Résultat consigné dans le rapport du lot.

## Hors périmètre

- Le panel lui-même (qualify/dismiss), la persistance des items en attente, le RBAC soutien
  : déjà déployés (code `5f7481b`, alembic `0053`).
- Les autres recherches/filtres (recherche serveur des événements, etc.).
- Aucune migration.

## Tests

- TDD : test R3 écrit d'abord (rouge), puis R1 (vert).
- Suite complète en fin de run : exporter `TEST_DATABASE_URL` et `REDIS_URL` d'après
  l'exemple du message d'erreur de `tests/conftest.py` (~lignes 50-60 ; valeurs réelles dans
  le fichier — la base doit porter « test » dans son nom, garde dure conftest), puis :
  `env -u PYTHONPATH -u VIRTUAL_ENV .testenv/bin/python -m pytest -m "not accessibility" -q`.
- Interdit : pytest en arrière-plan (deux pytest sur la même base se corrompent mutuellement).
- `ruff check` et `ruff format` sur tout fichier Python modifié.
