# Rapport QA e2e — Lien « Qualification HelloAsso » + correctif filtre

Date : 2026-12-11 — Cible : http://127.0.0.1:8129 (instance Flask jetable, UI français)
Compte : bureau-e2e@example.com (rôle bureau, sans 2FA). Testeur : persona QA e2e (browser_exec).
Spécification de référence : /home/petitdadm/Assoportail/specs/2026-12-11-lien-qualification-filtre.md (lecture seule).

## VERDICT GLOBAL

**PASS — 0 blocant** (1 anomalie documentée sur B3, hors périmètre du lot — voir ci-dessous)

## Comportements

- **[B1] Bouton « Qualification HelloAsso » sur /members/** : **PASS**
  - Preuve DOM : ordre des `a.btn` = `['Bénévoles', 'Soutiens', 'Qualification HelloAsso', 'RGPD', 'Exporter CSV', 'Nouveau membre']` — le bouton est immédiatement après « Soutiens ».
  - Attributs : `href="/members/helloasso/qualification"`, `class="btn btn-outline-secondary btn-sm"` (identiques à « Soutiens »), icône `<i class="bi bi-check2-square me-1">`.
  - Preuve visuelle : `01-membres-qualification-button.png` — bouton visible en style secondaire outline avec icône case à cocher, aucun rendu cassé.

- **[B2] Page /members/helloasso/qualification affiche l'item en attente** : **PASS**
  - Preuve DOM (ligne de tableau) : `['Dana', 'Testcase', 'Adhesion Test', '20,00 €', '01/12/2026', '990001', '2 bénéficiaires sans email distinguable', 'Qualifier']` — nom, commande 990001, motif ambiguë (2 bénéficiaires sans email distinguable), montant 20,00 € conformes au seed.
  - Titre de page : « Adhésions à qualifier (1) ».
  - Preuve visuelle : `02-qualification-item-pending.png`.

- **[B3] Action « Qualifier » → section d'assignation avec recherche + 4 utilisateurs** : **PASS (avec anomalie)**
  - Le lien « Qualifier » (`href="/members/helloasso/qualification?qualify=999001"`, GET — aucun POST) ouvre la section « Assigner à un membre existant ».
  - Champ de recherche : `<input type="search" id="user-search" data-list-filter="qualification-users" placeholder="Filtrer par nom, prénom ou email…">` — présent et conforme.
  - Liste : 4 `<label class="list-group-item d-flex gap-2 align-items-center py-2">` dans `#qualification-users` — Marie Exemple, Bureau Test, Jean Test, Yves Test (radio + nom + email + badge).
  - Preuve visuelle : `02b-qualification-assignation-4-utilisateurs.png`.
  - **Anomalie (non bloquante)** : le contrat B3 parle de « badges de rôle » ; les badges rendus sont des badges de **statut de compte** (« Compte actif » vert, ou « En attente » sinon — cf. template `helloasso_qualification.html:109-113`). Aucun badge de rôle n'est rendu. Ce panel est explicitement **hors périmètre** de la spec (« Le panel lui-même (qualify/dismiss)… : déjà déployés », code `5f7481b`) ; l'écart est donc préexistant et relève d'une formulation du contrat, pas d'une régression du lot testé.

- **[B4] Filtre « yves » → seul « Yves Test » visible** : **PASS [CORRECTIF SOUS TEST — VALIDÉ]**
  - Extrait JS (après `fill_input('#user-search', 'yves')`) :
    - Marie Exemple : `inlineDisplay="none"`, `computedDisplay="none"`, `offsetParent=null` → masqué
    - Bureau Test : `inlineDisplay="none"`, `computedDisplay="none"`, `offsetParent=null` → masqué
    - Jean Test : `inlineDisplay="none"`, `computedDisplay="none"`, `offsetParent=null` → masqué
    - Yves Test : `inlineDisplay=""`, `computedDisplay="flex"`, `offsetParent≠null` → **seul visible**
  - Le correctif R2 (`item.style.setProperty('display','none','important')` dans `app.js:248`) fonctionne : le `display:none` inline l'emporte désormais sur `.d-flex{display:flex!important}` de Bootstrap. Le bug d'origine (style inline battu) est corrigé.
  - Preuve visuelle : `03-qualification-filtre-yves.png`.

- **[B5] Filtre « zzz » → 0 item visible** : **PASS**
  - Extrait JS : les 4 items ont `computedDisplay="none"` et `offsetParent=null` ; `visibleCount: 0`.
  - Note : aucun élément `[data-list-filter-empty]` n'existe dans ce panel (pas de message « aucun résultat ») ; le contrat B5 n'exige que 0 item visible — conforme.
  - Preuve visuelle : `04-qualification-filtre-zzz-vide.png`.

- **[B6] Vidage du champ → 4 items de nouveau visibles** : **PASS**
  - Extrait JS (après `fill_input('#user-search', '')`) : les 4 items ont `inlineDisplay=""` (propriété retirée — restauration du display porté par les classes, conforme à R2), `computedDisplay="flex"`, `offsetParent≠null` ; `visibleCount: 4`.
  - Preuve visuelle : `05-qualification-filtre-vide-restaure.png`.

- **[B7] Zéro erreur JS console** : **PASS — console propre**
  - Hook `window.addEventListener('error')` + `unhandledrejection` + wrap `console.error` installé via `Page.addScriptToEvaluateOnNewDocument` (CDP) avant le parcours rejoué intégralement (déconnexion → login → dashboard → /members/ → qualification → Qualifier → B4 → B5 → B6).
  - `window.__qaErrors` = `[]` à chaque lecture (après chaque navigation et chaque interaction). Aucune erreur JS sur tout le parcours instrumenté.
  - Le parcours initial (avant installation du hook) ne présentait aucune anomalie visible (rendus corrects, aucune alerte de script).

## Blocants

Aucun.

## Console / anomalies

- **Console** : propre (0 erreur, 0 rejection, 0 `console.error` sur le parcours instrumenté ; hook actif sur tous les documents chargés après installation).
- **Serveur** : `server.log` — 0 réponse 5xx. Les seuls non-200 sont `GET /login → 404` (navigation initiale hors `/auth/login`, antérieure au parcours) et `GET /favicon.ico → 404` (cosmétique, préexistant). Toutes les routes testées en 200 : `/members/`, `/members/helloasso/qualification`, `/members/helloasso/qualification?qualify=999001`.
- **Anomalie B3** : badges = statut de compte (« Compte actif »), pas badges de rôle — panel hors périmètre du lot, préexistant (voir B3).
- **Cosmétique (hors contrat)** : le badge jaune « 2 bénéficiaires sans email distinguable » du tableau est tronqué en overflow horizontal dans la colonne « Raison » (visible sur captures 02/02b/03) ; préexistant, hors périmètre.
- **Périmètre respecté** : aucun POST `/qualify` ni `/dismiss` émis — l'item en attente « Dana Testcase » est intact en fin de parcours (« Adhésions à qualifier (1) », ligne toujours présente). Aucun utilisateur créé/supprimé. Réseau limité à 127.0.0.1:8129.

## Couverture

**Testé** : B1 (DOM + visuel), B2 (DOM + visuel), B3 (DOM + visuel, section d'assignation), B4/B5/B6 (états JS `display` inline/computé + `offsetParent` + captures), B7 (console via hook CDP sur parcours complet + server.log).

**Non testé (et pourquoi)** :
- Soumission du formulaire de qualification (POST `/qualify`, `/dismiss`) — interdit par le contrat (ne pas modifier l'item pending).
- Panels Réglages HelloAsso / Soutiens et le chemin de navigation historique — hors périmètre B1→B7.
- Liste des événements (contre-exemple « forme voisine » du filtre, spec MD-4) — hors contrat B1→B7.
- Badge de rôle attendu par le formulation de B3 — n'existe pas dans l'implémentation du panel (préexistant, hors périmètre du lot) ; écart documenté plutôt que « testé ».
- Le parcours initial de login (avant installation du hook console) n'était pas instrumenté ; le parcours complet a été rejoué déconnecté/reconnecté pour couvrir B7 de bout en bout.

## Preuves

- `01-membres-qualification-button.png` — B1
- `02-qualification-item-pending.png` — B2
- `02b-qualification-assignation-4-utilisateurs.png` — B3
- `03-qualification-filtre-yves.png` — B4
- `04-qualification-filtre-zzz-vide.png` — B5
- `05-qualification-filtre-vide-restaure.png` — B6

Aucun mot de passe n'apparaît dans les captures, ce rapport ou les logs (formulaire de login jamais capturé après saisie).
