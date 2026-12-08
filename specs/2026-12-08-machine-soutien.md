# Spec : champ « Soutien » sur les machines

Date : 2026-12-08 — Statut : validée (donnée d'ordre mainteneur, lot-soutien)

## Contexte

L'association veut tracer, pour chaque machine, un texte libre de « soutien »
(qui/quoi soutient la machine). Ce texte doit être modifiable depuis la fiche
de la machine et visible dans la popup Leaflet de la carte.

## Périmètre

1. **Modèle/DB** : `Machine.soutien` — `Text`, nullable. Migration Alembic
   `0046` propre (add/drop column simples, pas d'`IF EXISTS` aveugle),
   chaînée sur `0045`.
2. **Fiche machine** : champ « Soutien » dans le formulaire création/édition
   (`MachineForm` + `form.html`, surface atteinte depuis la page détail via le
   bouton « Modifier » — convention du repo : tous les champs s'éditent là).
   - Limite **2000 caractères côté formulaire** (`Length(max=2000)`) ; en DB
     c'est du `Text` sans contrainte de taille (décision mainteneur : champ
     libre sans validation métier). À documenter dans le code.
   - POST non vide → persisté (stripped) ; vide ou whitespace → `NULL` (jamais
     de chaîne vide « » parasite) — même motif que `notes`.
   - GET édition → pré-rempli.
   - Affichage lecture seule « Soutien » dans la section « Informations » de
     la page détail (échappement HTML Jinja).
3. **Popup Leaflet** : le seul Leaflet existant du repo est la carte vitrine
   `/vitrine/map` (carte des centres) ; sa popup porte les informations de la
   machine installée (nom, billet de blog). Le soutien y est ajouté sous la
   forme « Soutien : … », label français.
   - La réponse qui alimente la popup contient le texte soutien **échappé
     HTML** : le route vitrine échappe (`html.escape`) avant de l'insérer dans
     `centers_data` ; le template l'insère tel quel (pas de second `esc()`
     côté client, sinon double-échappement affiché). XSS : `<script>` dans
     soutien ⇒ sortie échappée, jamais de `<script>` brut.

**Ne couvre PAS** : la fiche PDF (`fiche.html`), la page publique machine
(`p/<id>`), l'import/export CSV, l'API. Aucun changement d'UI ailleurs que la
fiche/le formulaire machine et la popup de la carte.

## Maquettes

Niveau : statique — micro-ajout d'un champ sur des surfaces existantes
(formulaire, liste d'informations, popup), motifs du repo réutilisés tels
quels. Pas de maquette (pas de nouvel écran).

## §1 Modèle / migration

- La colonne `machines.soutien` existe après `flask db upgrade` (type `text`,
  nullable) et disparaît après `flask db downgrade` d'un cran.
- Le modèle expose `Machine.soutien` (`Mapped[str | None]`, `Text`,
  `nullable=True`).

## §2 Formulaire fiche machine

- POST `/machines/new` et `/machines/<id>/edit` avec `soutien="…"` → valeur
  persistée (espaces trimmés).
- POST avec `soutien=""` ou `"   "` → `NULL` en base (pas `""`).
- GET `/machines/<id>/edit` → le textarea est pré-rempli avec la valeur.
- POST avec 2001 caractères → refusé (erreur de validation), rien n'est
  persisté ; 2000 caractères → accepté.
- GET `/machines/<id>` → la page détail affiche le label « Soutien » et la
  valeur, échappée HTML (pas d'injection via ce champ).

## §3 Popup Leaflet (carte vitrine)

- Machine avec soutien installée dans un centre : la réponse `/vitrine/map`
  contient, dans les données qui alimentent la popup, le soutien échappé HTML
  (`html.escape`) ; la forme brute `<script>…</script>` n'apparaît nulle part
  dans la réponse.
- Le label « Soutien » figure dans le template de la popup.
- Machine sans soutien (ou sans installation) : donnée `machine_soutien` vide
  (`None`), aucune ligne « Soutien » affichée dans la popup.

## Tests

- `tests/unit/test_machine_soutien.py` (nouveau fichier, un test par
  propriété §1–§3 ci-dessus) :
  - §1 : migration jouée sur une base scratch dédiée (subprocess
    `flask db upgrade` / `flask db downgrade`, base créée/détruite par le
    test) — colonne présente/après, type text, nullable.
  - §2 : POST create/edit, vide→NULL, whitespace→NULL, pré-remplissage GET,
    limite 2000/2001, affichage détail échappé.
  - §3 : extraction du JSON `const centers = …` de la réponse `/vitrine/map` :
    valeur == `html.escape(soutien)`, absence de la forme brute dans la
    réponse, absence de second `esc()` client sur ce champ (piège de
    double-échappement), label présent, cas sans soutien (`None`).
- TDD : les tests ont été écrits et exécutés en ROUGE avant implémentation
  (12 échecs observés) ; deux correctifs de tests en route vers le vert
  (bug `str(URL)` qui masquait le mot de passe, assertions d'échappement
  alignées sur §3) — verts.
- Pas de test tautologique : la valeur attendue de la popup est calculée par
  `html.escape` (propriété « sortie échappée »), complétée par l'absence de la
  forme brute dans la réponse.
- En fin de run : suite complète `-m "not accessibility"` + ruff + format +
  `ty check .` (baseline 0).

## Hors périmètre (noté, non tranché)

- **« le leaflet existant des machines »** : le repo n'a qu'un seul Leaflet
  (carte vitrine des centres). Interprétation retenue : c'est lui, sa popup
  portant les infos machine. Si un map « machines » dédié était entendu, il
  n'existe pas — à trancher par le mainteneur (le changement popup est
  isolé, facile à déplacer).
- Fiche PDF et import CSV : le soutien n'y apparaît ni ne s'y importe
  (non demandé).
- Pas de limite DB (Text) : une écriture > 2000 caractères hors formulaire
  (API future, seed) passerait — décision mainteneur assumée.
