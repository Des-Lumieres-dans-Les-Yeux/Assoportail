# Corbeille contenu annulable — Documents, images Social, témoignages

Date : 2026-12-20 (amendé 2026-12-21 — R11). Statut : **spec — validation
maquette attendue (BENETNATH), aucun code modifié à ce jour**.

Demande user verbatim : « mets en place comme diggy, avec corbeille en haut.
ça me plait. » puis « je vais dormir. poursuis » (2026-12-20) — validation de
la direction §7 de l'étude `2026-12-20-etude-frictions.md` : soft delete
annulable + corbeille commune dans la navbar, motif diggypaper (validé sur le
staging diggypaper le 2026-12-20). Amendement du 2026-12-21 : « à la
suppression, c'est la poubelle qui devrait avoir l'effet visuel, plutôt qu'un
message en plus » — tranché par R11 (effet corbeille, pas de bandeau).

## 1. Périmètre

Trois modèles couvrent quatre types de contenu (étude §2.2 / §7) :

| Modèle | Types couverts | Route(s) de suppression actuelle |
|---|---|---|
| `Document` (`app/models/document.py:109`) | documents **+ médias tombola** (même modèle, table d'association `tombola_documents`) | `documents/routes.py:458` (enregistrement + fichier disque + Drive) ; `tombola/routes.py:517` (supprime le `Document` lui-même) |
| `SocialPostImage` (`app/models/social.py:186`) | images des posts social | `social/routes.py:429` (permission `UserPermission.SOCIAL`, pas bureau) |
| `CenterFeedback` (`app/models/center.py:186`) | témoignages du livre d'or | `centers/routes.py:2100` (suppression directe) |

Hors périmètre (lots suivants, étude §9) : lot 1 anomalies P1
(`members.delete` L3, `purge-inactive` POST seul, confirm inline legacy),
lot 2 annulations en ligne L1 (inscriptions, machines d'événement…),
suppressions hard des entités métier (événements, machines, centres, membres…).

## 2. Exigences

**R1 — Soft delete.** Migration (révision suivante après la tête 0057 en prod)
ajoutant à `documents`, `social_post_images` et `center_feedbacks` :
`deleted_at` (`DateTime(timezone=True)`, nullable, **indexé**) et
`deleted_by_id` (FK `users.id`, nullable, `ondelete SET NULL`). Aucun soft
delete n'existe aujourd'hui sur le portail (grep `deleted_at|is_deleted`
`app/models/` = 0 — étude §2.1).

**R2 — Les 4 routes de suppression deviennent soft.** Elles posent
`deleted_at`/`deleted_by_id` au lieu de `db.session.delete` :
`documents/routes.py:458`, `tombola/routes.py:517`, `social/routes.py:429`,
`centers/routes.py:2100`. **Les fichiers sont conservés** (disque + Drive) —
supprimés uniquement au purge (R6). La route tombola conserve la gestion de
l'association `tombola_documents` (ligne d'association maintenue jusqu'au
purge ; la galerie tombola exclut les documents corbeillés via R3). Aucun
flash visible en succès : la corbeille réagit (R11), annonce sr-only (MD-6).
Aucun `data-confirm` sur ces routes (MD-4 — motif diggypaper : suppression
immédiate + restaurable).

**R3 — Les listings excluent les supprimés.** Toutes les surfaces de lecture
filtrer `deleted_at IS NULL` : liste et **routes de téléchargement/partage**
(`drive_web_link`, download) des documents, galerie médias tombola (y compris
la page publique `/p/<slug>`), images des posts social (détail, digest,
sélecteur d'images), livre d'or (y compris `global_guestbook` public). La
restauration fait réapparaître l'élément sans migration de données.

**R4 — Corbeille navbar** (maquette validée :
`specs/mockups/2026-12-20-corbeille-navbar/`, capture `capture.png`). Icône
`bi-trash` dans l'ul de droite de `base.html` (navbar-dark bg-dark,
`base.html:169-193`), **avant le lien profil**, visible bureau uniquement.
Badge compteur (masqué si 0), `aria-label` « Corbeille (N éléments) ».
Déroulé Bootstrap ancré sous l'icône (droite, ~520 px, scrollable) : filtre
client, sections DOCUMENTS / SOCIAL / TÉMOIGNAGES, chaque ligne = nom (+
contexte « · Tombola X » le cas échéant) + « Supprimé par X · date » +
bouton Restaurer (icône `arrow-counterclockwise`), note « Conservés 30 jours
puis supprimés définitivement. ». Fermeture Échap / clic extérieur (natif
Bootstrap). Pas de JavaScript inline (PLAN.md) : le déroulé s'appuie sur
`data-bs-toggle="dropdown"`.

**R5 — Restauration.** Route `POST` (CSRF), `@bureau_required`, remet
`deleted_at`/`deleted_by_id` à NULL. Soumission en htmx depuis le panneau :
la ligne disparaît, le badge décrémente (swap out-of-band), le panneau reste
ouvert — pas de rechargement ni de flash succès (R11, MD-6). Image orpheline
(post social supprimé en hard) : non restaurable, flash d'erreur visible
(MD-5).

**R6 — Purge.** Tâche Celery `app/tasks/trash.py` — **ajoutée à l'`include`
de `make_celery` (`app/tasks/__init__.py:13-25`) + entrée `beat_schedule`
(:28+) + test d'enregistrement** (règle skill : toute tâche nouvelle).
Quotidien ~04h00 (MD-3) : suppression définitive des éléments
`deleted_at < now − 30 j` + fichiers (disque ; Drive best-effort) + lignes
`tombola_documents` + images dérivées
(`SocialPostProcessedImage`, cascade). Échelonnement par type (motif diggy
4h/4h30/5h) = option non retenue (MD-3).

**R7 — Cascade post → images.** La suppression hard d'un `SocialPost` emporte
ses images (y compris corbeillées) — vérifier le `cascade` existant de la
relationship `SocialPost.images` (`app/models/social.py:186+`) et s'y
conformer (MD-5).

**R8 — Visibilité / droits (MD-2).** v1 = corbeille **bureau uniquement**
(icône + panneau + restauration). Les détenteurs de `UserPermission.SOCIAL`
peuvent supprimer des images mais ne voient pas la corbeille ; la
restauration d'images social reste bureau. À confirmer par le bureau.

**R9 — Tests (TDD, suite verte, flux `TEST_DATABASE_URL`).** Soft delete pose
les champs + conserve fichiers ; listings excluent (un test par surface,
y compris publiques) ; restauration (+ orpheline) ; purge (enregistrement +
effet + fichiers) ; navbar (badge masqué à 0, bureau uniquement, aria-label,
flag d'effet corbeille posé/consommé) ; la permission SOCIAL de suppression
d'images est inchangée.

**R10 — Maquette validée écran par écran avant tout run**
(frontend-mockup-confirm) ; micro-décisions MD-1..MD-6 exposées et tranchées.

**R11 — Effet visuel à la suppression : la corbeille (amendement 2026-12-21,
demande user).** Pas de bandeau flash : c'est l'icône corbeille de la navbar
qui a l'effet visuel — **pop simultanée icône + badge (~350 ms, one-shot)**
déclenchée par une classe CSS posée via un flag serveur au rechargement de la
page après suppression (flag consommé au rendu, l'animation ne se rejoue pas).
Annonce `aria-live` sr-only « « {nom} » déplacé vers la corbeille. » — rien de
visible à l'écran, mais les lecteurs d'écran sont informés. CSS
`prefers-reduced-motion: reduce` → pas d'animation (badge mis à jour
sobrement). Le CSS vit dans un fichier statique, aucun JS inline (PLAN.md).
Réservé aux types soft-deleted : les suppressions hard (L2/L3) gardent leur
confirmation `data-confirm`, sans pop. Restauration : la ligne disparaît du
panneau + badge décrémenté (R5), pas de flash succès ; flash visible
uniquement en cas d'échec (MD-5).

## 3. Micro-décisions (arbitrage avec la maquette)

- **MD-1** : rétention **30 jours** (convention diggypaper).
- **MD-2** : corbeille **bureau uniquement** en v1 (R8).
- **MD-3** : purge **quotidienne ~04h00**, tâche unique (pas d'échelonnement).
- **MD-4** : **aucune confirmation** sur les 3 types de suppression soft
  (immédiate + restaurable = UX diggypaper validée).
- **MD-5** : image corbeillée orpheline (post hard-supprimé) : non
  restaurable, purge avec le post.
- **MD-6** (amendé 2026-12-21) : **pas de flash visible en succès** —
  suppression : pop corbeille (R11) + annonce sr-only « « {nom} » déplacé
  vers la corbeille. » ; restauration : ligne disparue du panneau + annonce
  sr-only « « {nom} » restauré. » ; flash visible uniquement en cas d'échec.

## 4. Contexte vérifié (fichier:ligne)

- Routes : `documents/routes.py:458` (enregistrement + fichier disque +
  Drive), `tombola/routes.py:517-556` (supprime le `Document` + fichier),
  `social/routes.py:429-444` (`permission_required(UserPermission.SOCIAL)`),
  `centers/routes.py:2100-2109` (direct, flash « Témoignage supprimé. »).
- Modèles : `Document` (`document.py:109` : `stored_filename`, `subdir`,
  `original_filename`, `mime_type`, `size_bytes`, `drive_file_id`,
  `drive_web_link`, `uploaded_by_id`) ; `SocialPostImage` (`social.py:186` :
  `post_id`, `document_id` FK nullable, `stored_filename`, `position`,
  `is_featured`, `crop_data`, `processed_images`) ; `CenterFeedback`
  (`center.py:186` : `submitted_by` str, `content`, `rating`,
  `is_published`, `center_id`/`machine_id` FK).
- Navbar : `base.html:37` (navbar-dark bg-dark, Bootstrap 5.3.3), droite
  `:169-193` (profil `person-circle` + prénom + badge « Bureau »
  `bg-warning text-dark` ; Déconnexion `box-arrow-right`).
- Celery : `app/tasks/__init__.py:13-25` (`include`), `beat_schedule` `:28+`.
- Migration : prod alémbic **0057** (skill asso:portail) ; nouvelle révision
  après cette tête.
- Référence pattern : diggypaper corbeille commune (spec
  `2026-12-20-corbeille-commune-generalisation.md` §9 navbar, §9bis pluriels,
  §9ter icône profil ; staging validé 2026-12-20). L'effet corbeille (R11)
  va plus loin que le toast d'undo diggy : le retour visuel est porté par la
  corbeille elle-même, pas par un message éphémère.
- Étude : `specs/2026-12-20-etude-frictions.md` (§2.2 inventaire, §3 modèle
  L0-L3, §7 candidats corbeille).
- Maquette : `specs/mockups/2026-12-20-corbeille-navbar/index.html`
  (Bootstrap 5.3.3 vendorisé, icônes Bootstrap Icons officielles inline,
  4 états : navbar fermée, déroulé peuplé, état vide, effet corbeille à la
  suppression — pop icône + badge figé au pic).

## 5. Découpage des runs (après validation)

1. **Run backend** : R1 (migration) + R2 (4 routes soft, retrait des flashs
   succès, flag `trash_bump` posé) + R3 (filtres listings/téléchargements) +
   R5 (restauration htmx + partiel `trash/_panel.html` + helpers service) +
   R6 (tâche purge) + R9 (tests backend).
2. **Run frontend** : R4 (navbar + déroulé) + R11 (effet corbeille : flag
   `trash_bump` consommé au rendu, classe CSS, annonce sr-only,
   reduced-motion) + R9 (tests rendu navbar).
3. Gates harness à chaque run (ruff check + format, suite), maquette déjà
   validée, commit `Approved-by:` selon harness, push sur feu vert user.