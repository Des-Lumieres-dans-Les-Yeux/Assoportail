# HelloAsso P3 — import des dons simplifié

Statut : **approuvée** — décision D1 « ok pour tout P1→P5, P3 simplifié » + décision
CERFA « les CERFA sont déjà générés par helloasso […] on génère les CERFA uniquement
pour les dons saisis dans le portail » (spec 2026-12-09-helloasso-integration.md §5 P3
+ §8). Pas de backfill (D3).

La P4 (tombola) est implémentée et committée — **hors périmètre** : ne pas toucher au
code d'import tombola ni à sa spec. Aucune autre spec P3/P5 n'existe dans le repo.

## Contexte vérifié (2026-12-11, fichier:ligne)

- `app/services/helloasso.py` :
  - `HelloAssoItem` (l.105-134) : `id`, `amount` (centimes, validé ≥ 0), `state`,
    `type`, `order` (`HelloAssoOrderRef` l.84-89 : `id`, `date` datetime, `payer`),
    `user` (bénéficiaire, email optionnel), `name` optionnel.
  - `HelloAssoPayer` (l.72-81) : `email` optionnel, `first_name`, `last_name` —
    **aucune adresse** dans le payload v5 des items.
  - `HelloAssoClient.get_membership_items` (l.243-281) : `GET {base}/organizations/
    {slug}/orders` avec `formType=Membership` (filtre côté serveur) + `from` +
    pagination ; `_flatten_orders` (l.173) aplatis les items sous leur commande.
  - `sync_helloasso_memberships` (l.577-792) : boucle items Membership/Processed,
    savepoints `begin_nested`, dédup par `helloasso_item_id`, warnings nommés ;
    `_resolve_from_date` (l.831-862) et `_update_sync_watermark` (l.865-887,
    **ne recule jamais**, max).
- `app/tasks/helloasso_sync.py` : tâche `tasks.sync_helloasso` — gardes credentials +
  `HelloAssoSettings.get().sync_enabled`, appelle `sync_helloasso_memberships`,
  résumé « imported N new membership(s) », exception → raise.
- `app/models/treasury.py` : `TransactionSource` StrEnum (l.44-49 : manual/event/
  expense/donation/membership — minuscules) ; colonne `source` String(20) **sans enum
  en base** (l.103-105) → ajouter une valeur = changement de code seul ; champs donateur
  l.111-121 ; `cerfa_number` l.124. **Pas de `helloasso_order_id`** → migration.
- Exclusion CERFA : `app/blueprints/treasury/routes.py:232` `_CERFA_SOURCES =
  (DONATION, MEMBERSHIP)` + `_donation_or_redirect` (l.235-255 : source hors tuple →
  flash + redirect) ; bouton CERFA de `detail.html:22` conditionné au même tuple →
  une source `helloasso` est **automatiquement exclue** sans toucher à ces deux zones.
- Rendus source : dropdown filtre `list.html:48-55` ; libellés if/elif `detail.html:
  64-69+` ; export XLSX `routes.py:588-606` (`source_labels`) ; choix SOURCE du
  formulaire manuel `forms.py:23` — **inchangé** (le bureau ne doit pas pouvoir saisir
  une transaction source `helloasso` à la main).
- Tests : `tests/unit/test_helloasso_{hotfix_sync,oauth,p2b2_ui,qualification,sync_p2}.py`
  et `test_tombola_helloasso.py` (P4, 23 tests) — tous conservés verts sans retouche.

## Micro-décisions (réversibles)

- **MD-1 — 1 commande = 1 Transaction.** Items Don `Processed` groupés par `order.id` :
  montant = somme des centimes des items → euros (Decimal, Numeric(12,2)) ; date =
  `order.date.date()` ; dédup par `helloasso_order_id = str(order.id)` (unique).
- **MD-2 — source `helloasso`.** Nouvelle valeur `TransactionSource.HELLOASSO =
  "helloasso"` (minuscules, cohérent avec l'existant). `_CERFA_SOURCES` et
  `detail.html:22` **inchangés** → les dons importés ne sont jamais éligibles CERFA.
- **MD-3 — donateur = payeur.** `payer.first_name/last_name/email` →
  `donor_first_name/donor_name/donor_email` ; pas d'adresse en v5 →
  `donor_address/donor_zip/donor_city/donor_description/donation_type` = NULL ;
  `created_by_id` = NULL (import système) ; `type` = income ; `category` = NULL.
- **MD-4 — description** = `Don HelloAsso — commande <id>` (déterministe, traçable).
- **MD-5 — fetch dédié.** Nouvelle méthode `HelloAssoClient.get_donation_items`
  (même endpoint `/orders`, `formType=Donation`, mêmes paramètres `from`/pagination) —
  `get_membership_items` **inchangé** (protection non-régression).
- **MD-6 — pas de ligne pending pour les dons.** Le circuit de qualification
  (`helloasso_pending_items`) est propre aux adhésions (rattachement utilisateur) ;
  un don n'a pas de rattachement. `Refunded`/`Cancelled` → skip (state ≠ Processed).
  Échec isolé par savepoint → warning nommé (id commande + montant), le run continue.
- **MD-7 — orchestration.** Nouvelle fonction `sync_helloasso_donations(client_id,
  client_secret, org_slug, from_date=None) -> int`, même structure que
  `sync_helloasso_memberships` (`_resolve_from_date`, client, pagination, savepoint,
  `_update_sync_watermark` sur la date max importée). La tâche `tasks.sync_helloasso`
  appelle adhésions **puis** dons sous les mêmes gardes (credentials, sync_enabled) ;
  résumé combiné « imported N membership(s), M donation(s) » ; exception → raise
  (inchangé). Watermark partagé = sûr (ne recule jamais).
- **MD-8 — micro-UI trésorerie.** Option `helloasso` « HelloAsso » dans le dropdown
  filtre (`list.html:48-55`) ; branche de libellé dans `detail.html` (if/elif) et dans
  `source_labels` de l'export XLSX (`routes.py:588`). `forms.py:23` inchangé.
  Micro-réglage pur — pas de maquette.

## Exigences

- **R1 — Migration 0055** : `transactions.helloasso_order_id` String(100), nullable,
  **unique**, **indexé** ; `down_revision` = tête P4 (0054) ; downgrade : suppression
  de la colonne. Mapping modèle dans `treasury.py`. Chaîne de révisions 0053→0054→0055
  intacte. (Plusieurs NULL autorisés : les transactions manuelles/event/etc. n'en ont
  pas.)
- **R2 — `TransactionSource.HELLOASSO = "helloasso"`** ; `_CERFA_SOURCES` inchangé.
- **R3 — `sync_helloasso_donations`** : fetch `formType=Donation` (items Processed
  uniquement), groupement par commande (MD-1), création Transaction (MD-3/MD-4, source
  helloasso, helloasso_order_id), dédup (order_id déjà présent → skip), savepoint par
  commande, warning en cas d'échec, mise à jour du watermark, retour du compte créé.
- **R4 — Tâche** : adhésions puis dons, résumé combiné, gardes inchangées,
  exception → raise.
- **R5 — Micro-UI trésorerie** (MD-8).
- **R6 — Tests** (section ci-dessous).

## Tests (TDD — rouge d'abord, puis vert)

Fichier `tests/unit/test_helloasso_p3_dons.py` (httpx mocké, **zéro réseau sortant**) :

1. Migration : colonne présente, nullable, unique, indexée ; chaîne 0054→0055.
2. Import : une commande à 2 items Don Processed → 1 Transaction (montant = somme/100
   en Decimal, date, description MD-4, donateur MD-3, source helloasso, order_id).
3. Dédup : second run sur les mêmes commandes → 0 création, aucun doublon.
4. Skip : items `Refunded`/`Cancelled` → aucune Transaction.
5. Savepoint : échec d'insert sur une commande → warning nommé, les autres commandes
   sont importées, le run se termine normalement.
6. Exclusion CERFA : `_donation_or_redirect` sur une source helloasso → redirect
   (inéligible) ; une source donation manuelle → éligible (cas témoin).
7. Orchestration : la tâche appelle les deux fonctions de synchro (mocks), résumé
   combiné ; `sync_enabled=False` → skip ; credentials manquants → skip.
8. UI : dropdown filtre contient l'option helloasso ; libellé « HelloAsso » en
   détail ; `source_labels` d'export contient helloasso.
9. Non-régression : les suites adhésions/qualification/P4 restent vertes sans retouche.

Commandes (venv de test du repo `.testenv`, depuis la racine) :

- Ciblée : `.testenv/bin/python -m pytest tests/unit/test_helloasso_p3_dons.py -q`
- Suite complète (en dernier) : `.testenv/bin/python -m pytest tests -q -m "not
  accessibility"` avec l'environnement de `~/.hermes/cache/scratch/asso-conv-verify-env`
  (`TEST_DATABASE_URL` port 55440, `REDIS_URL` port 56380 — voir
  `references/assoportail-local-tests.md` de la skill portail).
- Lint : `ruff check` **et** `ruff format` sur les fichiers modifiés (deux gates
  distinctes ; format uniquement après la suite complète terminée).
- **Jamais de pytest en arrière-plan** (deux pytest sur la même base se corrompent).

## Hors périmètre

- P5 (lien de renouvellement) — lot séparé, maquette d'abord.
- Backfill (D3), traitement des remboursements (Refunded au-delà du skip), cash-out,
  webhooks, checkout.
- CERFA pour les dons importés (jamais — décision §8 de la spec d'extension).
- `forms.py:23` (formulaire manuel de trésorerie) — inchangé.
- `get_membership_items` et le flux de synchro adhésions — inchangés.