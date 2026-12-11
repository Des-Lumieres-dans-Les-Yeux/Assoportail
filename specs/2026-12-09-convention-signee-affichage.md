# Spec — Convention signée affichée dans la section « Convention de prêt »

Date : 2026-12-09 · Statut : **approuvée** (OK user 2026-12-09 + demande du dépliant « Version initiale » ; maquette validée) · Taille : petite — **aucune migration**

## Problème
Le PDF signé (signature électronique ou scan) n'apparaît que dans « Documents à signer » (demandes complétées). La section « Convention de prêt » de la fiche centre ne lit que `center.convention_document` — l'original non signé. Demande user : le document signé remplace l'original dans cette section ; l'original reste retrouvable derrière un dépliant « Version initiale ».

## État actuel vérifié (fichier:ligne)
- `app/blueprints/centers/templates/centers/detail.html:157-183` — section « Convention de prêt » : ligne original (nom en lien → `documents.download`, taille + `téléversé le %d/%m/%Y` :166-169, bouton × détacher :171-179, form `convention_detach` + data-confirm « Le fichier reste dans la galerie »).
- `detail.html:185-219` — boutons bureau : Régénérer/Générer (:187-193), Aperçu PDF (:195-198, rendu live), Téléverser un fichier existant (:200-219, motif `<details>`/`<summary class="btn …">`).
- `detail.html:403-423` — section complétée : `<details>` (summary « N demande(s) complétée(s) ») ; ligne : `signé le {{ sr.submitted_at.strftime('%d/%m/%Y') }} par {{ sr.submitter_name }}` + « Télécharger le signé » → `documents.download` sur `sr.signed_document`.
- `app/blueprints/centers/routes.py:207` — route `detail` ; selectinload `signing_requests` + `document` + `signed_document` (:219-220).
- `app/models/center.py:84-88,106-108` — `convention_document_id` (FK documents.id, SET NULL) + relationship `convention_document`.
- `app/models/center.py:294+` — `SigningRequest` : `document_id` :308, `signed_document_id` :311, `status` (enum `SigningStatus`), `submitted_at` :328 (nullable), `submitter_name` :329 (nullable), `signature_method` String(20) nullable :332, relationships `document` / `signed_document`.
- `routes.py:1704` `_store_signed_document` (catégorie `convention_signee` :1712) — appelé par le flux scan (:1775→:1783) et le flux électronique (:1892→:1904, nom `convention_signee_{slug}.pdf`).
- `routes.py:474` — « Régénérer »/« Générer » crée un NOUVEAU `Document` (catégorie `convention_generee`) à chaque appel → nouvel id.
- `app/services/signature.py:56` — `format_fr_date` (PAS un filtre Jinja : calculé côté route, cf. `routes.py:1690`).

## Comportement cible (niveau affichage — aucune migration, aucune route neuve, aucune dépendance)
- **R1** — Route `detail` : calculer `signed_convention` = demande complétée (même filtre que `completed_signing` existant) la plus récente (`submitted_at` desc, NULL en dernier) ayant `signed_document` non None et `document_id == center.convention_document_id` (uniquement si `center.convention_document` non None). Exposer au contexte + la date du badge calculée en route via `format_fr_date(sr.submitted_at.date())`.
- **R2** — Si `signed_convention` existe, la section « Convention de prêt » affiche dans le même encadré (mêmes classes existantes) :
  - ligne principale : icône document + nom de fichier EN LIEN (`documents.download` → `signed_convention.signed_document`, target _blank comme aujourd'hui) + badge `bg-success-subtle text-success border border-success-subtle` « Signé le {date_fr} par {submitter_name} » + `<small class="text-muted">` « {size_bytes/1024 arrondi 1} Ko — {méthode} ».
  - méthode : `signature_method` ∈ (drawn, imported) → « signature électronique » ; = scan → « scan téléversé le {signed_document.uploaded_at:%d/%m/%Y} » ; NULL/autre → fragment omis (small = « {taille} Ko »).
  - `submitted_at` NULL → badge sans date (« Signé par {name} ») ; `submitter_name` NULL → badge sans « par … ».
  - dépliant `<details>` (FERMÉ par défaut) en bas de l'encadré, séparé par une fine bordure : summary `small text-muted` « Version initiale » ; au dépliage : nom du fichier original EN LIEN (`documents.download` sur `convention_document`) + « · {taille} Ko · téléversé le {%d/%m/%Y} » + bouton × (form `convention_detach` + data-confirm inchangés).
- **R3** — Sinon : affichage actuel inchangé (ligne avec ×, pas de badge, pas de dépliant).
- **R4** — Pas de convention (pointeur NULL) : « Aucune convention enregistrée. » inchangé — PAS d'affichage signé même si des demandes complétées existent.
- **R5** — Boutons bureau inchangés ; « Aperçu PDF » reste le rendu live non signé.
- **R6** — Section « Documents à signer » inchangée (y compris lignes complétées + « Télécharger le signé »).
- **R7** — Deux demandes complétées sur le même document → la plus récente `submitted_at` l'emporte. Demande complétée avec `signed_document` NULL → pas d'affichage signé.
- **R8** — Régénération ou téléversement après signature → nouveau document (nouvel id) → pas de correspondance → la section revient à l'état non signé (comportement naturel, aucun code dédié).

## Contraintes
- Périmètre minimal (ponytail) : `app/blueprints/centers/routes.py` (contexte de la route `detail`) + `app/blueprints/centers/templates/centers/detail.html` (section Convention) + nouveau fichier de tests. Aucun autre fichier.
- Réutiliser les classes existantes (badge subtle, `<details>`/`<summary>` comme detail.html:404 et :200). Pas de CSS neuf sauf strict nécessaire.
- Aucune migration, aucune dépendance, aucune route nouvelle.
- Maquette validée ( hors repo, dossier gitignoré) : `specs/mockups/2026-12-09-convention-signee-section/` (`mockup-convention-signee.html` + captures). Libellés et structure visuels y font foi.

## Tests — `tests/unit/test_convention_signee_display.py` (nouveau fichier, pattern `tests/unit/test_signing_electronic.py` : test client + fixtures existantes du répertoire)
1. Convention + demande complétée (drawn) portant sur le pointeur → nom du signé présent + badge « Signé le » + nom du signataire + « signature électronique » + dépliant « Version initiale » + nom du fichier original présent.
2. `signature_method='scan'` → « scan téléversé le ».
3. `signature_method=NULL` → ni « signature électronique » ni « scan téléversé » (fragment méthode omis).
4. Aucune demande complétée → pas de badge, pas de dépliant ; ligne actuelle présente (× détacher).
5. Demande complétée portant sur un AUTRE document (régénération) → affichage non signé pour le document courant.
6. Deux demandes complétées sur le même document → la plus récente `submitted_at` s'affiche.
7. Demande complétée avec `signed_document=NULL` → pas d'affichage signé.
8. Pas de convention (pointeur NULL) + demande complétée → « Aucune convention enregistrée. » présent, pas d'affichage signé.
9. Détacher : form `convention_detach` présent dans le dépliant (data-confirm inchangé).
10. Suite complète de régression verte.

## Hors périmètre
- `specs/2026-12-09-signature-electronique.md` — déjà implémentée (commit `abdb058`, déployée prod 2026-12-09) ; NE PAS ré-implémenter.
- Section « Documents à signer », galerie, `convention.html` (rendu PDF), API, autres pages centres.
- Backfill des colonnes d'audit des anciennes demandes (repli R2 NULL prévu).