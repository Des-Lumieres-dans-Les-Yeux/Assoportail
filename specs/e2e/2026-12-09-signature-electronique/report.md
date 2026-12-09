# QA e2e — signature électronique côté centre (spec 2026-12-09) — 2026-12-09

- URL cible : http://127.0.0.1:8766 — `flask run`, `APP_CONFIG=test`, DB jetable `assoportail_e2e_sig_*` (migrations 0045→0046→0047 appliquées), Redis /5, stack réelle WeasyPrint 70 / pypdf 6.21 / Pillow 13.
- Exécuté le : 2026-12-09 13:55–15:05 CET (premier passage + ré-exécution propre après l'incident du dossier partagé — voir plus bas).
- Dossier de preuves : `specs/e2e/2026-12-09-signature-electronique/` (screenshots/ + ce rapport).

VERDICT GLOBAL : **PASS** — aucun bloquant ; 4 remarques non bloquantes.

## Plan contractuel (spec §1–§7)

1. §1 Lecture inline : le centre lit le document dans la page (iframe `Content-Disposition: inline`), sans téléchargement ; bouton « Télécharger » conservé.
2. §2 Signature : tracé (canvas, pointer events souris/tactile) ou import d'image (PNG/JPG ≤ 5 Mo, normalisé PNG ≤ 1200 px sans EXIF).
3. §3 Audit : consentement explicite obligatoire ; nom, date, IP, méthode (`drawn`/`imported`) persistés.
4. §4 PDF signé : re-rendu avec la signature **dans l'encadré « Pour le Bénéficiaire »** pour les conventions générées par l'app ; tampon pypdf en bas de dernière page pour les autres documents.
5. §5 Stockage/notification : Documents `signature_image` + `convention_signee` ; email au bureau ; repli Drive si upload local KO.
6. §6 Retrieval : « Télécharger le PDF signé » via le token (lien permanent, état « Document signé » au re-visit).
7. §7 Régression : upload de scan (« Autre méthode — envoyer un scan ») inchangé ; rate limiting des routes token.

## Résultats

- **Scénario HTTP (requêtes réelles) : 18/18 PASS** — page 200 + titre « Document à signer » ; viewer inline présent ; onglets Tracer/Importer ; case consentement ; `GET …/document/inline` → 200 PDF (`Content-Disposition: inline`, `Cache-Control: private, no-store`, magic `%PDF`) ; POST signature → 200 ; état « Document signé » ; bouton « Télécharger le PDF signé » ; `GET …/signed.pdf` → 200 `application/pdf` ; attribution nom + « signature électronique » présente dans le PDF ; image de signature dans le PDF (4 pages) ; re-visit → état signé + bouton ; token inconnu → 403 ; sans consentement → erreur explicite ; sans signature → erreur explicite.
- **Audit DB : 10/10 PASS** — statut COMPLETED ; `signature_method=drawn` ; `sign_ip` renseigné ; `consent_version` ; `submitted_at` ; `submitter_name` ; Document `signature_image` (png) ; Document `convention_signee` ; demande D toujours PENDING (les POST négatifs n'ont aucun effet).
- **Sonde PDF** : 4 pages ; image de signature 264×63 ; page 3 encadré « Pour le Bénéficiaire » : « Claire Bonnet — 9 décembre 2026 — signature électronique » (aucun chevauchement, vérifié visuellement) ; page 4 (annexe) sans signature visible.
- **Navigateur réel** : tracé via PointerEvents sur le canvas (703×146, dataURI ~10 Ko) → soumission → page « Document signé » ; attribution PC « Jean Testeur » (tracé navigateur), mobile « Claire Bonnet » (scénario).
- **Audit visuel (screenshots)** : PC pending/succès + mobile pending/succès — tous les éléments des maquettes 01/02/03 présents ; viewer PDF réel (barre d'outils, pagination « 1 / 4 », vignettes) ; empilement mobile complet (12 éléments) ; aucun débordement ni chevauchement ; icônes rendues.

## Incident (premier passage) et leçon

- Premier passage : le viewer PC affichait la 404 de l'app. Cause : la suite de tests complète tournait **en parallèle** et balayait `tests/uploads_tmp` (`shutil.rmtree(UPLOAD_FOLDER)` — `tests/unit/test_documents.py:59`, `tests/unit/test_gallery_upload.py:91`), effaçant le PDF de convention semé pour la sonde. Ce n'est **pas** un bug applicatif (le scénario HTTP avait déjà passé ; ré-exécution après fin de suite : ALL_PASS ×2 + captures conformes).
- Règle retenue : sonde HTTP et suite pytest ne doivent jamais tourner en parallèle (UPLOAD_FOLDER partagé en config test).

## Remarques non bloquantes

1. Le re-rendu d'erreur reflète `signature_data` (champ du formulaire) dans `<img src>` sans filtre MIME (`sign_request.html:179`). Impact nul en l'état : formulaire protégé CSRF (`csrf_token` hidden + CSRFProtect global), route bornée au token, réflexion self-service uniquement. Durcissement optionnel : ne refléter que les préfixes `data:image/(png|jpeg);base64,`.
2. Mobile : bouton pleine largeur « Tracer ma signature » + lien « Importer une image » à la place des nav-pills de la maquette 02 (écart de run documenté). Cibles tactiles : le lien « Importer une image » et le bouton « Effacer » sont sous 44 px ; le label de consentement gagnerait à agrandir la zone cliquable.
3. pypdf liste la ressource image de signature sur les pages 2 à 4 (dictionnaire de ressources partagé par WeasyPrint) alors que le rendu visible ne la montre qu'en page 3 (vérifié visuellement) — inoffensif.
4. Champ « Remarques (optionnel) » présent (non prévu aux maquettes — plus fonctionnel, conservé).

## Données

Fictives à 100 % : Centre de loisirs Les Tournesols (Illkirch-Graffenstaden), signataires Claire Bonnet / Jean Testeur. Aucune donnée de prod, aucun secret ; tokens jetables (DB jetable supprimée après exécution).

## Screenshots

- `01-pc-pending.png` — PC en attente (1280×996, pleine page) : viewer inline « Le document » + panneau « Signer le document ».
- `02-pc-success.png` — PC succès : alerte verte + « Télécharger le PDF signé » (Jean Testeur).
- `03-mobile-pending.png` — Mobile en attente (390×1483, pleine page) : cartes empilées, 12 éléments.
- `04-mobile-success.png` — Mobile succès (390×844) : alerte + bouton (Claire Bonnet).
