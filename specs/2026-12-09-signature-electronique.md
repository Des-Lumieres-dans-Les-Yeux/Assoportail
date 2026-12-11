# Spec : Signature électronique des conventions (côté centre)

Date : 2026-12-09 — Statut : approuvée (user, 2026-12-09 — spec + maquettes validées)

## Contexte

Aujourd'hui le centre signe en téléchargeant la convention, l'imprimant, la
signant, la scannant puis en renvoyant le PDF (flux existant
`SigningRequest` + page `/centers/sign/<token>`). Objectif : lire le document
directement dans la page, signer en tracant ou en important une image, et
obtenir automatiquement le PDF signé — le tout depuis le lien token, sur PC
comme sur smartphone. Décision user 2026-12-09 : le tampon va **dans
l'encadré « Pour le Bénéficiaire »** de la convention générée par l'appli.

## Périmètre

1. Visualisation inline du document sur la page de signature.
2. Signature « tracé » (canvas doigt/souris) ou « import d'image » (PNG/JPG).
3. Consentement + identité : nom, case d'acceptation, notes ; piste d'audit
   (date, IP, méthode, version du consentement).
4. Génération du PDF signé : re-rendu dans l'encadré Bénéficiaire (convention
   générée par l'appli) ou tampon bas de dernière page (autres documents).
5. Stockage + notification : réutilisation du flux existant (Document, Drive,
   mail bureau, statut COMPLETED).
6. Récupération du PDF signé : bouton de téléchargement (page de succès et
   revisit du lien token).
7. Repli « scan » : formulaire d'upload PDF existant conservé en option
   secondaire.
8. Layout responsive PC/smartphone selon maquettes validées.

Ne couvre PAS : signature au clavier (police cursives) ; signature côté
« Prêteur » (asso) ; envoi du PDF signé par mail au contact du centre ;
signature qualifiée (PSQ) / horodatage tiers ; réutilisation d'une signature
entre demandes ; signataires multiples.

## Maquettes (frontend)

- Niveau : statique — Statut : validées par le user 2026-12-09
- Chemin : `specs/mockups/2026-12-09-signature-electronique/`
  (01 PC tracé, 02 mobile tracé, 03 confirmation mobile ;
  bootstrap.min.css vendorisé + icônes SVG inline — captures déterministes)
- Ajouter `specs/mockups/` au `.gitignore` (artefacts de travail).
- Style existant conservé : page autonome Bootstrap 5.3.3 (pas de base.html),
  `bg-light`, cartes, libellés actuels repris verbatim (« Votre nom »,
  « Remarques (optionnel) », « Télécharger »).

## §1 Visualisation inline du document

- La page de signature affiche le document dans un viewer intégré (PDF servi
  en inline : route autorisée par le même token, même limiter 30/h,
  `Content-Disposition: inline`, `Cache-Control: private, no-store`).
- Le bouton « Télécharger » reste disponible (repli, dont navigateurs
  mobiles réfractaires à l'affichage inline — à vérifier sur vrai appareil
  iOS/Android pendant le dev ; ce n'est pas un bloquant).
- Document absent : message existant conservé.

## §2 Signature (tracé ou import)

- Mode « Tracer » : canvas en pointer events (tactile + souris), rendu net
  (devicePixelRatio), export PNG ; bouton « Effacer ».
- Mode « Importer » : fichier PNG/JPG (≤ 5 Mo), aperçu affiché avant envoi.
- Serveur (les deux modes) : ré-encodage Pillow — vérification du format,
  conversion RGBA, recadrage des marges vides, redimensionnement ≤ 1200 px de
  large, export PNG sans métadonnées (EXIF supprimé par ré-encodage).
- Image invalide, animée ou trop volumineuse : erreur explicite, formulaire
  conservé. Signature obligatoire (tracé ou import) sauf repli scan (§7).

## §3 Consentement et identité

- « Votre nom » requis (existant). Case obligatoire : « J'ai lu la convention
  et je l'accepte. Ma signature (tracé ou image importée) vaut signature
  électronique du document. » + texte d'auteur expliquant ce qui est conservé
  (nom, date, adresse IP).
- « Remarques » optionnelles (existantes).
- Migration `signing_requests` : `signature_method`
  (`drawn|imported|scan`), `sign_ip`, `consent_version`,
  `signature_document_id` (FK `documents` SET NULL).

## §4 PDF signé

- **Convention générée par l'appli** (Document category `convention` issue de
  `generate_convention` — marqueur fiable à prévoir, ex. colonne dédiée ou
  catégorie dédiée, au choix du builder, testé) : re-rendu de
  `_render_convention_html(center)` avec l'image de signature placée dans la
  `.sig-box` « Pour le Bénéficiaire » (dans `.sig-space`) + ligne d'attribution
  (nom, date, « signature électronique »), via WeasyPrint. Aucun calcul de
  coordonnées : le placement suit le template.
- **Autres documents** (convention uploadée, tout autre PDF) : tampon = image
  + bloc d'attribution (nom, date, « signature électronique », référence de la
  demande), apposé en bas de dernière page sans chevaucher le texte
  (overlay pypdf — dépendance existante).
- Fidélité assumée (cas re-rendu) : le PDF signé est régénéré depuis le
  template et les données courants au moment de la signature ; si les données
  du centre ont changé depuis l'envoi, le PDF signé reflète l'état à la
  signature.

## §5 Stockage et notification

- Réutilisation du flux existant : Document (type CONTRACT, category
  `convention_signee`), upload Drive optionnel sinon disque, statut
  COMPLETED, `submitted_at`, `submitter_name`, `notes`, notification mail du
  bureau.
- L'image de signature est stockée comme Document (category `signature_image`)
  et liée via `signature_document_id`.
- Rate limiting : les routes existantes (`/sign/<token>` 10/h, download 30/h,
  clé ip:token) couvrent les nouveaux endpoints ; le POST signature hérite du
  limiter de la route.

## §6 Récupération du PDF signé

- Route de téléchargement du PDF signé autorisée par le token (404 si token
  inconnu/annulé, 404 si pas encore signé ; limiter 30/h).
- Page de succès après signature : « Document signé » + bouton « Télécharger
  le PDF signé » + mention que l'association est notifiée.
- Revisit du lien token après achèvement : état « déjà signé » + bouton de
  téléchargement à la place du formulaire.

## §7 Repli scan

- Le formulaire existant (nom + PDF ≤ 20 Mo + remarques) reste disponible
  derrière « Autre méthode — envoyer un scan » (section repliable, secondaire).
- Comportement inchangé ; `signature_method=scan`.

## §8 Responsive PC / smartphone

- ≥ 992 px : deux colonnes (viewer | signature). < 992 px : empilé, viewer à
  ~50 % de hauteur avec défilement interne, validation en fin de formulaire.
- Cibles tactiles ≥ 44 px, pas de scroll horizontal à 390 px de large.
- Les maquettes validées sont la référence du run.

## Tests

- §1 : route inline → `Content-Disposition: inline` ; cas token inconnu /
  annulé / document absent (403/404 existants) ; limiter inchangé.
- §2 : normalisation (recadrage, resize ≤ 1200, EXIF absent après
  ré-encodage) ; rejets image non image / animée / > 5 Mo / base64 corrompu.
- §3 : POST sans nom ou sans consentement → erreur + formulaire conservé ;
  champs d'audit écrits (méthode, IP, version, Document signature lié).
- §4 : convention générée → image présente dans le PDF rendu
  (vérification `pypdf` ressources de page) + PDF valide ; autre document →
  image apposée en dernière page, nombre de pages inchangé ; bloc
  d'attribution extractible (texte).
- §5 : COMPLETED + Document `convention_signee` créé + notification bureau
  appelée (mock) ; repli Drive → disque.
- §6 : téléchargement signé (OK / 404 jeton inconnu-annulé / 404 non signé) ;
  page de succès contient le bouton.
- §7 : flux scan existant toujours vert (régression).
- TDD : tests rouges avant implémentation ; pas de test tautologique ; suite
  complète + `ruff check` + `ruff format --check` en fin de run.

## Hors périmètre (noté, non tranché)

- Envoi du PDF signé par mail au contact du centre (en plus du bureau).
- Signature électronique côté « Prêteur » par le bureau.
- Le template autonome `sign_request.html` ne charge pas bootstrap-icons alors
  qu'il utilise des classes `bi` (icônes probablement absentes aujourd'hui) —
  à corriger au passage ou à traiter séparément.