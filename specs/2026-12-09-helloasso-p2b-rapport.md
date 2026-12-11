# Rapport de lot — HelloAsso P2b : soutiens sans compte + réglages portail

Date : 2026-12-09. Dépositaire : `main`. Commits du lot :

- `9daa690` — feat(helloasso): soutiens sans compte + réglages portail (P2b-1)
- `90bee27` — feat(members): page Soutiens + réglages HelloAsso portail (P2b-2)

Contrat de référence : `specs/2026-12-09-helloasso-p2b-soutiens.md`.
Décisions utilisateur : **1-b** (soutiens importés sans compte portail,
affichage dédié) et **2-a** (réglages métier en portail ; credentials
jamais saisis ni affichés — code open-source). Maquettes P2b-2 validées
par l'utilisateur (« OK pour moi ») :
`specs/mockups/2026-12-09-helloasso-p2b/` (01-soutiens, 02-soutiens-vide,
03-reglages — gitignoré).

## P2b-1 (`9daa690`) — données + synchro

Périmètre §1 R1-R9 : `name` d'item capté (défensif), table dédiée
`helloasso_supporters` (MD-A), table `helloasso_settings` (singleton id=1),
classification actif/soutien par sous-chaînes insensibles à la casse
(MD-B), import soutien sans compte ni email bureau, dédup par
`helloasso_item_id` (MD-E), watermark avancé aussi sur soutiens (R6/MD-D),
priorité `from_date` paramètre > watermark > `start_date` portail > env >
30 j (R7/MD-C), skip propre de la tâche si `sync_enabled=False` (R8).
Comportement par défaut rétrocompatible : motifs vides ou JSON illisible →
tout actif (chemin P2 inchangé).

7 fichiers : modèles + exports, service (+143), tâche (+7), migration 0050,
tests `test_helloasso_supporters.py` (605 l), spec.

Vérifications indépendantes : suite 722 passed / 2 skipped ; ruff 0.9.0
clean ; probe migration 0050 sur base jetable OK (up/down, colonnes,
contraintes, defaults, non-régression 0048/0049 — base supprimée après) ;
revue indépendante **approve** (0 bloquant, 8 non bloquants ci-dessous) ;
CI `9daa690` **ALL_GREEN** (CI, Deploy, harness — ~343 s).

Note MD-A : table dédiée au lieu de `Membership.user_id` nullable —
dévation documentée du littéral de l'option 1-b, arbitrage technique
réversible proposé à l'utilisateur (pas de réponse à ce jour).

## P2b-2 (`90bee27`) — UI portail (bureau uniquement)

Périmètre §2 R1-R5 : `GET /members/soutiens` (liste triée order_date
décroissant, mailto, badge « Expiré », état vide, filtre client, pied de
page synchro + watermark) ; `GET+POST /members/helloasso/parametres`
(sync_enabled switch, supporter_patterns textarea → JSON avec lignes vides
ignorées, start_date nullable, watermark lecture seule, PRG + flash, CSRF
FlaskForm + hidden_tag) ; bouton « Soutiens » sur la liste des membres.
**Aucun champ credential** (2-a) — défendu en trois couches : absence de
champ, texte explicatif, test de non-régression `test_no_credential_fields`.

6 fichiers : `forms.py` (+16), `routes.py` (+74/−1), `list.html` (+4),
`soutiens.html` et `helloasso_settings.html` (nouveaux, extend `base.html`,
textes quasi verbatim des maquettes), `test_helloasso_p2b2_ui.py` (26
tests). Service/tâche/modèles/migration P2b-1 intacts ;
`add_helloasso_membership` non touché.

Vérifications indépendantes : suite complète **748 passed / 2 skipped**
(722 existants + 26 nouveaux) ; ruff 0.9.0 check+format clean ; revue
indépendante **approve** (0 bloquant, 5 non bloquants ci-dessous).

Micro-fixes assistant post-run (intégration) :

1. Montants au format français « 20,00 € » (maquette validée) — le run
   avait répliqué le pattern `%d` de trésorerie (« 20.00 € ») ; tri
   numérique conservé via `data-sort-value` (valeur Decimal brute).
2. `data-sort-value` ISO sur les colonnes date — sans cela le tri
   client-side (`app.js` parseFloat) retombait sur le numéro du jour du
   mois ; pattern `last_login_at` de `list.html`.

Contradiction de spec tranchée (signalée par le run, pas cachée) : R3
« start_date vide/invalide → NULL » vs R5 « date invalide → erreur et rien
ne change ». **R5 suivi** (contrat de test) : vide → NULL (succès),
invalide → erreur flashée, rien n'est enregistré.

## Commentaires des reviewers (13 — consignés)

### P2b-1 (revue `9daa690`, rapport `asso-p2b1-review-findings.md`)

1. PII en clair dans le log d'import soutien (`app/services/helloasso.py:543-547`)
   — réplique du pattern P1/P2 déjà signalé ; durcissement mask_email reporté
   à P2c par MD-F. *Disposition : P2c.*
2. `max_order_date` avancé en mémoire avant le flush du savepoint soutien
   (`service:540-542`) — rollback flush = watermark potentiellement avancé
   sur une commande non importée ; même classe que le chemin actif P2.
   *Disposition : P2c.*
3. Résumé de tâche invisible pour les soutiens (« imported 0 new
   membership(s) » alors que le watermark a avancé, `tasks:41`) — suggère un
   compteur soutiens. *Disposition : P2c.*
4. `HelloAssoSettings.get()` auto-crée + flush une ligne settings dès le
   premier run (`tasks:35`) — inoffensif, pattern `AssociationConfig.get()`
   assumé. *Disposition : accepté.*
5. Migration 0050 sans CHECK (id=1), `created_at`/`updated_at` sans
   server_default, `settings.updated_at` sans onupdate — cohérent avec
   0048/0049. *Disposition : accepté (l'absence d'onupdate est compensée
   par l'écriture explicite `updated_at` au POST réglages, P2b-2, testé).*
6. Lacunes de couverture : branche exception item soutien malformé,
   éléments non-chaînes dans les patterns, soutien dont le beneficiary
   existe déjà comme User. *Disposition : P2c.*
7. Tests sur Redis réel de test 56380 pour la purge `helloasso:*` —
   infra autorisée, pattern P1. *Disposition : accepté.*
8. `import json` en fonction au lieu de la tête de fichier (`service:394`) —
   stylistique. *Disposition : cosmétique.*

### P2b-2 (revue `90bee27`, rapport `asso-p2b2-review-findings.md`)

1. Tri client-side des colonnes date incorrect : `<th data-sort>` sans
   `data-sort-value` sur les `<td>` date (`soutiens.html:39-40,52-55`) —
   `app.js` retombait sur `parseFloat("01/12/2026")=1` → tri par jour du
   mois. *Disposition : **corrigé avant commit** (`data-sort-value` ISO,
   pattern `list.html:113`).*
2. `import json` en fonction (`routes.py:868`) — stylistique, comme P2b-1
   n°8. *Disposition : cosmétique.*
3. POST réglages invalide : les saisies sont perdues (le redirect PRG
   re-préremplit depuis la base, `routes.py:889-894`) — pattern répliqué de
   `add_helloasso_membership`. *Disposition : pattern préexistant répliqué,
   cohérent avec l'app.*
4. Pas de pagination sur `/members/soutiens` (`routes.py:848-850`) — table
   croissante sans borne ; cohérent avec `list_members` non paginé.
   *Disposition : à revoir si le volume explose.*
5. Montants ≥ 1000 € sans séparateur de milliers (« 1234,00 € »,
   `soutiens.html:51`) — cosmétique. *Disposition : cosmétique.*

## CI / déploiement

- CI `9daa690` : ALL_GREEN (CI, Deploy, harness).
- `90bee27` + ce rapport : push immédiat dans la foulée ; CI à vérifier
  après push. Anomalie G2 au pre-push : message de `90bee27` amendé avec
  l'annotation « sec: » (routes bureau + CSRF) — réécriture locale
  d'un commit non poussé, rien d'envoyé n'a été modifié.
- Prod VM (100.69.125.47) et staging (serv-ics-testing) toujours sur
  `985c9b7` : P1/P2/P2b non déployées.

## En attente

- Vérification CI du lot (`90bee27` + ce rapport) après push (règle post-push).
- `.env` réels (prod + staging) : `HELLOASSO_API_TOKEN` →
  `HELLOASSO_CLIENT_ID` / `HELLOASSO_CLIENT_SECRET` (+ conservation de
  `HELLOASSO_ORGANIZATION_SLUG`) — à faire avec l'utilisateur, l'agent ne
  lit jamais les secrets.
- Lot P2c : durcissements MD-F + commentaires 1, 2, 3, 6 (PII logs,
  watermark/savepoint, compteur soutiens, lacunes de couverture).
- D4 : validation live sandbox vs prod lecture seule (non bloquant —
  tests 100 % mockés).
- Confirmation utilisateur explicite de MD-A (table dédiée) — réversible.