# Spec — Annuler un transfert de machine

Date : 2026-12-11. Statut : **approuvée** (2026-12-11) — maquette validée
(« ok pour la maquette »), effet et droits validés (« ok pour l'effet, droits
identiques à déplacer/retirer ») ; MD-1 modifié par l'user : « Fenetre :
annulable quand on veut » (pas de fenêtre du jour) ; MD-7 ajouté le
2026-12-12 (réponse user « 2 » : l'annulation ne touche jamais au statut). Demande user verbatim : « il faudrait pouvoir annuler un transfert,
et que cela revienne au lieu précédent » (clic de déplacement raté sur la
fiche machine).

## Contexte vérifié (fichier:ligne)

- `MachineInstallation` (app/models/machine.py:145-215) : historique
  `installed_at` / `removed_at` ; index partiel `uq_machine_active_installation`
  (une seule ligne active par machine) ; `current_installation` (l.111-114).
- Déplacement (app/blueprints/machines/routes.py:357-504, `install()`) :
  installation active refermée (`removed_at = installed_at`, l.473) puis
  nouvelle installation créée (l.475-484), `machine.status = INSTALLED`
  (l.483), `_credit_volunteers_for_install` (l.487, un
  `VolunteerCredit` par bénévole sélectionné, source
  `MACHINE_INSTALLATION`, `machine_installation_id` = nouvelle installation),
  centre cible passé ACTIVE (l.437-439).
- `VolunteerCredit` (app/models/volunteer_credit.py:28+) : `source`,
  `machine_installation_id` nullable — révocables par suppression sur l'FK.
- Permissions `install()` : `any_permission_required(MACHINES, CENTERS)`
  (l.358) ; gabarit fiche machine, section « Installation en cours »
  (app/blueprints/machines/templates/machines/detail.html:190-236) : en-tête
  `d-flex justify-content-between` + bouton « Déplacer / Retirer »
  (`can_move` = bureau ou permission machines ou centres, l.191-208).
- Pas de `confirm()` natif dans les gabarits machines — motifs : modales
  Bootstrap existantes (modal unifié `machine_actions_modal.html`).

## Micro-décisions (exposées à l'user avec la maquette)

- **MD-1 — Fenêtre** : **annulable quand on veut** (verbatim user 2026-12-11 :
  « Fenetre : annulable quand on veut ») — aucune limite de date. Un transfert
  est annulable s'il existe une installation active A telle qu'une
  installation antérieure B existe avec `B.removed_at == A.installed_at`
  (signature d'un déplacement : B a été refermée par le mouvement). Seul le
  DERNIER transfert est annulable (A = installation active courante). Sinon
  le bouton est masqué et la route refuse.
- **MD-2 — Effet** : supprimer les `VolunteerCredit` dont
  `machine_installation_id == A.id` ; supprimer A ; `B.removed_at = None`
  (réouverture). **`machine.status` n'est PAS touché** (MD-7). Flash succès :
  « Transfert annulé — machine renvoyée à <lieu de B>. » (<lieu> =
  `location_label` de B : nom du centre ou « Chez <membre> »).
- **MD-3 — Centre cible** : son statut n'est PAS reconverti (si le move l'a
  activé à tort, le bureau le désactive manuellement — éviter de casser un
  partenariat légitime).
- **MD-4 — Droits** : identiques à `install()` —
  `any_permission_required(UserPermission.MACHINES, UserPermission.CENTERS)`.
- **MD-5 — UI** : bouton « Annuler le dernier transfert »
  (`btn btn-outline-danger btn-sm` + icône `bi-arrow-counterclockwise me-1`),
  à GAUCHE du bouton « Déplacer / Retirer » dans l'en-tête « Installation en
  cours », affiché seulement si annulable et `can_move`. Modale de
  confirmation (nouveau petit bloc dans detail.html, pas dans le modal unifié) :
  titre « Annuler le dernier transfert ? », corps nommant la machine
  (`display_name`), le lieu précédent (`location_label` de B + « installée
  depuis le <installed_at de B> »), et la mention des heures bénévoles
  retirées ; boutons [Annuler] `btn-outline-secondary` (dismiss) et
  [Confirmer l'annulation] `btn-danger` (soumet le formulaire POST).
- **MD-6 — Calcul du « annulable »** : propriétés sur le modèle `Machine`
  (`last_transfer` → tuple (A, B) ou None selon MD-1 ; `previous_location`
  inutile — B est accessible via last_transfer). La route GET n'est pas
  modifiée : le gabarit utilise les propriétés. Pas de nouvelle colonne,
  **pas de migration**.
- **MD-7 — Statut de la machine (décision user 2026-12-12, réponse « 2 »)** :
  l'annulation ne change JAMAIS le statut de la machine — elle ne reporte que
  le lieu. Une machine en maintenance (ou retirée) avec un transfert
  annulable conserve son statut après annulation ; dans le cas normal
  (statut INSTALLED posé par le move), il reste INSTALLED (aucune affectation
  nécessaire). Résout le signal du run du 2026-12-11 : MD-2 dans sa première
  version effaçait silencieusement un statut maintenance/retiré ;
  l'affectation `machine.status = INSTALLED` est supprimée de la route.

## Exigences

- **R1** — Propriétés `Machine.last_transfer` (MD-1/MD-6) : teste la
  signature (B refermée à la date A), la fenêtre du jour, l'existence d'une
  installation active ; retourne None sinon.
- **R2** — Route POST `machines.cancel_transfer`
  (`/machines/<int:machine_id>/cancel-transfer`, MD-4) : refuse (flash
  warning « Aucun transfert à annuler. », rien ne change) si
  `last_transfer` est None ; sinon applique MD-2 dans une seule transaction ;
  flash succès MD-2 ; redirection `_next` (safe_local_path) ou fiche machine.
- **R3** — Gabarit detail.html conforme MD-5 : bouton conditionnel
  (`can_move` ET `last_transfer` non None), modale de confirmation avec les
  noms réels (machine, lieu précédent, date), formulaire POST + csrf.
- **R4** — Les heures bénévoles du transfert supprimé sont retirées ; les
  crédits des AUTRES installations (y compris B) sont intacts.
- **R5** — Tests ci-dessous, zéro réseau sortant.

## Tests — `tests/unit/test_machine_cancel_transfer.py`

1. `last_transfer` : tuple (A, B) après un move — y compris ancien (pas de
   limite de date, MD-1) ; None si première installation (pas de B) ; None si
   machine en stock (pas d'installation active) ; None si signature absente
   (B.removed_at ≠ A.installed_at) ; seul le dernier move est annulable.
2. Route POST (bureau) : A supprimée, B réouverte (`removed_at` None),
   statut inchangé (INSTALLED), flash succès contenant le lieu de B.
   2bis. Machine en MAINTENANCE avec transfert annulable : bouton affiché,
   POST → A supprimée, B réouverte, statut reste MAINTENANCE, flash succès
   (MD-7).
3. Crédits : les `VolunteerCredit` de A supprimés ; ceux de B et d'une autre
   installation inchangés (R4).
4. Permissions : membre simple → refusé (403) ; anonyme → redirection login ;
   permission `machines` et permission `centres` seules → acceptées.
5. Refus : POST sans transfert annulable → flash warning, état DB inchangé.
6. Gabarit : bouton présent avec libellé exact + `btn-outline-danger` quand
   annulable ; absent sinon ; modale présente avec le nom de la machine et
   le lieu précédent (assertions DOM, pattern `TestEntryPoint` existant).

## Hors périmètre

- Annulation d'une « remise en stock » (`remove_installation` sans move) —
  autre parcours, autre spec si demandé.
- Annulation de plusieurs transferts successifs (seul le dernier, jour même).
- Reconversion du statut du centre cible (MD-3).
- Fiches publiques, QR codes, tokens, pannes/maintenance, export CSV.