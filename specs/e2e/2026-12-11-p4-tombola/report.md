# Rapport QA e2e — Lot P4 HelloAsso tombola

Date : 2026-12-11
Instance : http://127.0.0.1:8130 (jetable locale, Flask APP_CONFIG=development, lot P4 non committé)
Testeur : persona QA e2e (sous-agent isolé), navigateur réel (browser_exec), compte bureau `bureau-e2e@example.com` (login via le vrai formulaire `/auth/login`, session native).
Fixtures : tombola « Tombola Test P4 » (id 1, slug `tpp4e2e`), `helloasso_url` NULL au départ, 0 billet.
Méthode console : hook `Page.addScriptToEvaluateOnNewDocument` (console.error/warn + window.error + unhandledrejection → `window.__consoleErrors`), lu après CHAQUE navigation et interaction significative.

VERDICT GLOBAL : PASS (0 blocant)

## Comportements

- [P1] Pas d'URL → pas de boutons : **PASS** — sur `/tombola/1` (helloasso_url NULL) : DOM `{"hasBilletterie":false,"helloassoForm":false,"anyHelloassoInBody":false}` ; aucun `form[action*="import-helloasso"]`, aucun lien « Billetterie HelloAsso ». Preuve : screenshots/01-detail-sans-url.png + extrait DOM ci-dessus. NOTE : la carte d'upload CSV/XLSX PRÉEXISTANTE porte le titre « Importer les billets » (form action `/tombola/1/upload`) — fonctionnalité existante hors lot P4 ; le contrôle P4 a été fait sur le form action `import-helloasso` et l'absence de la chaîne « helloasso » dans le body.
- [P2] Saisie URL via la modale d'édition : **PASS** — modale `#modal-edit-tombola` : champ `input#edit-helloasso-url` présent, `{"type":"url","maxlength":"500","name":"helloasso_url"}`, label « Lien billetterie HelloAsso », texte d'aide « URL du formulaire de billetterie HelloAsso (bouton « Partager » du formulaire). Laisser vide pour masquer les boutons HelloAsso. ». Saisie de `https://www.helloasso.com/associations/dldly/formulaires/t-42` + clic « Enregistrer » → flash `alert-success` « Tombola mise à jour. », puis sur le détail : `{"link":{"href":"https://www.helloasso.com/associations/dldly/formulaires/t-42","target":"_blank","rel":"noopener","cls":"btn btn-outline-secondary btn-sm"},"importForm":{"action":"http://127.0.0.1:8130/tombola/1/import-helloasso","method":"post","hasCsrf":true},"importBtn":{"text":"Importer les billets","type":"submit"}}`. Preuve : screenshots/02-detail-avec-url.png (vérifiée visuellement : flash vert + les 2 boutons présents) + extrait DOM.
- [P3] Import sans credentials : échec gracieux, pas de 500 : **PASS** — vrai clic sur le `<button type=submit>` « Importer les billets » (HELLOASSO_BASE_URL vers port mort) → POST → redirection vers `/tombola/1`, page normale (titre « 🐴 Tombola Test P4 — Tombolas — Assoportail », pas d'« Internal Server Error »). Flash `alert-danger` : « Import HelloAsso échoué — import avorté, 0 billet créé. » (motif attendu « Import HelloAsso échoué — … »). 0 billet : alert info « Aucun billet importé. Utilisez le formulaire ci-dessus pour charger un fichier CSV ou XLSX. », aucune table de billets, flash danger indiquant « 0 billet créé ». Console : 0 erreur (l'appel API mort est côté serveur, pas de bruit console). Preuve : screenshots/03-import-echoue-danger.png (vérifiée visuellement : texte exact du flash danger) + extrait DOM.
- [P4] Scheme refusé (garde XSS) : **PASS** — modale, saisie `javascript:alert(1)` (le form est `novalidate` : le garde serveur est seul mobilisé), clic « Enregistrer » → redirection détail, flash `alert-danger` « Le lien billetterie doit être une URL http(s). » (texte exact attendu). Aucun enregistrement : à la réouverture de la modale, `fieldValueAfterRejection` = `https://www.helloasso.com/associations/dldly/formulaires/t-42` (URL précédente intacte) ; lien `href` toujours t-42, form `import-helloasso` toujours présent ; `alert(1)` jamais exécuté (console vide, aucun trace dans le DOM). Testé 2 fois (exécution initiale + réexécution pour capture visuelle propre) : même résultat. Preuve : screenshots/04-p4-javascript-refuse.png (vérifiée visuellement : flash danger + boutons t-42 toujours visibles) + extrait DOM.
- [P5] Vider le champ → boutons masqués : **PASS** — modale, champ URL vidé (focus + select + setter natif + dispatch input/change), « Enregistrer » → flash `alert-success` « Tombola mise à jour. », puis DOM `{"hasBilletterie":false,"linkFound":false,"importFormFound":false,"anyHelloasso":false}` : les deux boutons HelloAsso DISPARUS (empty → NULL). Réouverture modale : champ vide (`fieldValueOnReopen: ""` → NULL bien persisté). Rejoué une 2e fois + re-sauvegarde idempotente (NULL→NULL) : même résultat. Preuve : screenshots/05-p5-url-videe-boutons-disparus.png (vérifiée visuellement : flash vert, rangée d'actions limitée à Modifier/Mailing/Supprimer) + extrait DOM. État final de la tombola : `helloasso_url` NULL = état initial de la fixture (restauré).
- [P6] Console propre : **PASS** — 0 erreur JS console sur toutes les navigations/interactions du parcours P1→P5 (`/tombola/`, `/tombola/1` ×5, modales ×7, sauvegardes ×5, import ×1, rejets ×2) : tous les lectures de `window.__consoleErrors` = `[]`. Couverture : hook installé après la page de login — les navigations login/POST login ne sont pas couvertes par le hook (posées a posteriori) ; tout le parcours P1→P5 l'est. Aucune autre anomalie console.

## Blocants

- (aucun)

## Console / anomalies

- Console : 0 erreur sur l'ensemble du parcours P1→P5 (hook complet : console.error/warn, window.error, unhandledrejection).
- Anomalie d'outillage (pas un bug app) : `fill_input` sur `#edit-helloasso-url` dans la modale Bootstrap n'a pas modifié la valeur (silencieux) — contourné par setter natif + dispatchEvent('input'/'change') conformément à la méthode persona. Conséquence neutre : une soumission P4 prématurée a re-sauvegardé l'ancienne valeur t-42 (no-op).
- Observation UX (non bloquant) : collision de libellé — la carte d'upload CSV existante s'intitule « Importer les billets », comme le bouton d'import HelloAsso. Distinction faite par le form action ; à envisager si le bureau se trompe de bouton en prod.
- Les flashs Bootstrap s'effacent après quelques secondes (disparition observée entre deux appels) : captures prises dans le même appel que la lecture DOM, conformément au pitfall annoncé.

## Couverture

- testé : P1→P6 dans l'ordre, sur l'instance réelle, avec le vrai formulaire de login, vrais clics submit (boutons « Enregistrer » et « Importer les billets »), lectures DOM/flashs immédiates, 5 captures vérifiées visuellement, console monitorée en continu.
- non testé (hors plan P1→P6) : chemin heureux de l'import HelloAsso (R4 : commandes Processed, dédup order_ref, fallback email) — impossible sans credentials/réseau (port mort volontaire) ; couvert par les tests unitaires R5 côté dev. Contrôle d'accès de la route import (membre/anonyme) — hors plan persona. R1 migration, R5 tests, R6 absence de sync auto — non-UI, hors périmètre navigateur. Upload CSV, suppression tombola, pages membres/qualif/dons — interdits par le périmètre.

Preuves : `~/Assoportail/specs/e2e/2026-12-11-p4-tombola/screenshots/` — 01-detail-sans-url.png, 02-detail-avec-url.png, 03-import-echoue-danger.png, 04-p4-javascript-refuse.png, 05-p5-url-videe-boutons-disparus.png.
