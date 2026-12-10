# Spec — Hotfix synchro HelloAsso (prod) : email baille optionnel + dédup par item

Date : 2026-12-10 — Lot correctif déclenché par des données réelles de prod (sonde
lecture seule, API HelloAsso v5, slug organisation corrigé dans le `.env`).
Référence longue : `specs/2026-12-09-helloasso-integration.md` (P0→P2b) — **hors
périmètre de retouche**, seule la synchro est touchée ici.

## Constats vérifiés (prod, 2026-12-10, fenêtre 30 j, formType=Membership)

- API : token OAuth2 200, `/v5/organizations/<slug>/orders` 200. 8 commandes,
  11 items (9 `Membership`/`Processed`, 2 `Donation`).
- **Fait 1** : `user.email` ABSENT sur 11/11 items (HelloAsso v5 ne renvoie pas
  l'email du bénéficiaire sur ce endpoint) ; `order.payer.email` PRÉSENT sur 11/11.
- **Fait 2** : 3 commandes portent 2 items `Membership` à bénéficiaires DISTINCTS
  (prénom+nom différents, item ids différents).
- **Symptôme bloquant** : `HelloAssoItemUser.email` est requis
  (`app/services/helloasso.py:83`, `email: str`) → `ValidationError` pydantic →
  la page entière est rejetée (`app/services/helloasso.py:225-228`) → « imported 0 »
  à chaque run, en silencieusement « succeeded ».
- **Symptôme secondaire (Fait 2)** : la dédup chemin actif se fait par
  `helloasso_order_id` (`app/services/helloasso.py:559`) et la colonne est UNIQUE
  (`app/models/member.py:84`) → une commande à 2 adhérents n'en importerait qu'un.

## Règles

### R1 — Modèles : email optionnel
- `HelloAssoItemUser.email` → `str | None = None` (`app/services/helloasso.py:83`).
- `HelloAssoPayer.email` → `str | None = None` (`app/services/helloasso.py:65`) —
  défensif, même mécanique de blocage de page si un jour absent.

### R2 — Résolution d'email (chemin actif ET chemin soutien)
- Chaîne : `email = item.user.email if (item.user and item.user.email)
  else item.order.payer.email` (valeur possible : `None`).
- Les deux absents → item NON importé, `logger.warning` (ids commande + item),
  le run continue (le savepoint existant `app/services/helloasso.py:611-616`
  ne doit plus être l'unique garde : le warning doit être explicite et nommé).

### R3 — Chemin soutien (l. 525-545)
- Noms : toujours le bénéficiaire (`item.user or item.order.payer`) — inchangé.
- Email : résolution R2. Le `HelloAssoSupporter.email` reste NOT NULL : si R2
  renvoie `None`, skip + warning (même garde que R2).
- Pas d'autre changement : la dédup soutien par `helloasso_item_id` existe déjà.
- Les items soutien multi-par commande restent importables (aucun compte créé,
  les noms distinguent les lignes).

### R4 — Chemin actif : protection multi-bénéficiaires
- Pré-calcul PAR PAGE avant la boucle d'import : pour chaque commande, compter
  les items éligibles au chemin actif (`type == "Membership"`,
  `state == "Processed"`, NON classés soutien via `_is_supporter_item` +
  `supporter_patterns` déjà chargés l. 484).
- Si une commande a ≥ 2 items chemin actif ET qu'au moins un n'a pas de
  `user.email` → **skip TOUS les items chemin actif de cette commande** +
  `logger.warning` (order id, nombre d'items). Aucun compte, aucun import
  partiel. Rationale : l'email du payeur ne distingue pas deux personnes ;
  confondre deux comptes = donnée fausse. Le bureau qualifie manuellement via
  le flux existant (`add_helloasso_membership`).
- Si tous les items de la commande ont un `user.email` → import normal par item.
- Les items classés soutien ne comptent PAS dans ce décompte (R3).
- Effet de bord assumé et utile : tant que `supporter_patterns` est vide (réglages
  portail, défaut `[]` — `app/models/helloasso.py:149`), les items « soutien »
  tombent dans le chemin actif ; R4 les skippe au lieu de créer des comptes
  actifs à tort.

### R5 — Dédup par item (migration 0051)
- Nouvelle migration `migrations/versions/0051_*.py`, chaîne après
  `0050_helloasso_supporters_settings.py` (vérifier le `down_revision` réel).
- Table `memberships` :
  - ajouter `helloasso_item_id` Integer, nullable, index UNIQUE ;
  - retirer la contrainte UNIQUE de `helloasso_order_id`, conserver un index
    simple (`ix_memberships_helloasso_order_id`) — la colonne reste informative ;
  - downgrade symétrique (restaurer l'unique, retirer la colonne).
  - **NE PAS deviner les noms de contraintes** : les inspecter sur la base de
    test (`sqlalchemy.inspect` / `\d memberships`) et les utiliser tels quels.
- Modèle `Membership` (`app/models/member.py:84`) : ajouter
  `helloasso_item_id: Mapped[int | None]` (unique) ; `helloasso_order_id` passe
  en `unique=False, index=True` ; docstring mise à jour.
- Synchro (`app/services/helloasso.py:559`) : dédup
  `filter_by(helloasso_item_id=item.id)` ; à la création (~l. 597) renseigner
  `helloasso_item_id=item.id` en plus de `helloasso_order_id`.
- Auditer les autres usages de `Membership.helloasso_order_id` (grep) — aucun
  usage hors synchro/modèle vérifié à ce jour ; signaler tout écart trouvé.

### R6 — Hors périmètre explicite (lot P2c suivant)
- Mail bureau pour les membres non importés / non identifiables.
- Alerte sur erreur API persistante (403/5xx avalés → « succeeded »).
- Robustesse du parsing page (une forme inattendue tue toute la page).
- Watermark, beat, notifications existantes : inchangés.

## Tests (TDD — tests écrits AVANT le code)

Données **fictives uniquement** (repo open source — aucun nom, email, id de
commande réelle observée en prod ne doit figurer dans les fixtures).

1. Modèles : `HelloAssoItemUser` parse `{"firstName": "Jean", "lastName": "TEST"}`
   (sans email) sans erreur ; idem `HelloAssoPayer` sans email.
2. Actif, item seul, `user` sans email + `payer.email` présent → User créé avec
   l'email du payeur (`is_active=False`), Membership avec `helloasso_item_id`
   renseigné.
3. Commande à 2 items actif sans `user.email` (bénéficiaires distincts) → 0
   import, warning loggé, la commande SUIVANTE du même run est importée
   (le run continue).
4. Commande à 2 items actif AVEC `user.email` distincts → les 2 importés
   (2 memberships, item_id distincts).
5. Re-run du même payload (mêmes item ids) → 0 nouveau (dédup item_id), aucun
   doublon.
6. Item soutien (patterns configurés) sans `user.email` → importé dans
   `helloasso_supporters` avec email du payeur + noms du bénéficiaire.
7. Ni `user.email` ni `payer.email` → skip + warning, run continue.
8. Suite complète existante verte (non-régression, notamment
   `tests/unit/test_helloasso_sync_p2.py`, `test_helloasso_supporters.py`,
   `test_helloasso_p2b2_ui.py`).

## Contraintes

- Surface minimale (ponytail) : uniquement les points ci-dessus.
- Pas de commande réseau sortante, pas de commit (l'assistant commite après
  vérification).
- Gates nommés en fin de run : `.testenv/bin/ruff check` sur les fichiers
  modifiés, puis suite complète `.testenv/bin/python -m pytest -q` (env :
  `set -a; source ~/.hermes/cache/scratch/asso-conv-verify-env; set +a`).
- `ruff format` : NE PAS l'appliquer pendant le run (l'assistant le fait après
  la suite) ; se contenter de `ruff check`.
- Rapport final du run : fichiers touchés, règles R1-R5 livrées point par point,
  écarts éventuels, sortie des tests.
