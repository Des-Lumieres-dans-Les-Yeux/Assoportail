# Spec — P4 HelloAsso : lien billetterie + import des billets tombola

Date : 2026-12-11
Statut : validé par l'user (spec mère 2026-12-09 §5 P4, ligne statut : « P4 import des billets validé »)
Repo : ~/Assoportail — se construit par-dessus le commit du lot lien+filtre (3f645b1).

## 1. Intent

Connecter une tombola du portail à sa billetterie HelloAsso :
1. le bureau stocke l'URL du formulaire HelloAsso sur la tombola (`tombolas.helloasso_url`) ;
2. la page tombola affiche un bouton « Billetterie HelloAsso » (lien externe) et un bouton
   « Importer depuis HelloAsso » (action manuelle ; renommé le 2026-12-11 sur instruction
   utilisateur pour éviter la collision avec la carte CSV « Importer les billets ») ;
3. l'import crée un `TombolaTicket` par item de commande Processed, dédupliqué par
   `order_ref`, numérotation laissée à la route existante `assign` (tirage au sort OK).

Pas de synchronisation automatique pour la tombola : l'import est 100 % manuel (bouton).
Aucun webhook, aucun polling beat (P6 hors v1 — spec mère).

## 2. Faits vérifiés (swagger v5 officiel, 2026-12-11)

- `GET /organizations/{organizationSlug}/forms` — liste paginée des formulaires ;
  `FormLightModel` : `url`, `formType`, `formSlug`, `title`, `state`, `organizationSlug`.
- `GET /organizations/{organizationSlug}/forms/{formType}/{formSlug}/orders` — commandes
  d'un formulaire (params : `from`, `to`, `pageIndex`, `pageSize`, `continuationToken`,
  `withDetails`, `sortOrder` — mêmes conventions que l'endpoint `/orders` déjà utilisé).
- Enum `FormType` = CrowdFunding, Membership, Event, Donation, PaymentForm, Checkout, Shop —
  **aucun type « raffle/tombola »** : la discovery se fait par l'URL saisie par le bureau,
  pas par un type deviné.
- Schéma `Statistics.Order` : `id`, `date`, `payer`, `items`, `payments`, `formSlug`, `formType`.
- Schéma `Statistics.OrderItem` : `id`, `name`, `type`, `state`, `amount`, `user`,
  `tierDescription`, `ticketUrl`… — **pas de champ `quantity`** → mapping 1 item = 1 billet.
- Mot-clés raffle/tombola/lottery : 0 occurrence dans le swagger.
- Code existant réutilisable (`app/services/helloasso.py`) : `HelloAssoClient` (OAuth2
  client_credentials + rotation refresh + cache token), modèles Pydantic
  (`HelloAssoPayer`, `HelloAssoOrderRef`, `HelloAssoItemUser`, `HelloAssoItem`, `HelloAssoPage`),
  pagination déjà gérée dans `get_membership_items`.
- Code tombola existant : `Tombola` (name, slug, draw_date, range_min/max, anonymized_at,
  winner_ticket_id…) et `TombolaTicket` (email NOT NULL String(254) indexé, first_name,
  last_name, phone, ticket_number NULLABLE, order_ref String(100) NULLABLE) ;
  routes `upload` (POST — supprime tous les billets puis réinsère), `assign`
  (POST — ne remplit que les `ticket_number IS NULL`, refuse si anonymisée),
  `edit` (POST uniquement — formulaire dans la modale de `detail.html`, champs name + draw_date).
- **Aucun test unitaire tombola n'existe** (`tests/unit/` : 0 fichier) → nouveau fichier.

## 3. Exigences

### R1 — Migration 0054
Colonne `tombolas.helloasso_url` : `String(500)`, nullable. Révision alembic depuis `0053`.
Downgrade : drop column. Aucune autre modification de schéma (pas de colonne source/nouveau
sur `tombola_tickets` — la dédup utilise `order_ref` existant).

### R2 — Saisie de l'URL (modale d'édition)
Dans la modale `#modal-edit-tombola` de `detail.html` : champ « Lien billetterie HelloAsso »
(`input type="url"`, même pattern que le champ `name` existant, placeholder explicatif du
type d'URL attendu). La route `tombola.edit` persiste `helloasso_url` (chaîne vide → NULL).
Aucun nouveau champ dans `create` (l'URL se saisit après création, dans la modale).

### R3 — Page tombola (detail.html)
Si `tombola.helloasso_url` est renseigni :
1. bouton « Billetterie HelloAsso » — lien externe (`href` = URL stockée, `target="_blank"`,
   `rel="noopener"`), `btn btn-outline-secondary btn-sm` + icône `bi` (pattern des voisins) ;
2. bouton « Importer depuis HelloAsso » (renommé le 2026-12-11, instruction utilisateur) —
   formulaire POST `tombola.import_helloasso`
   (`csrf_token` hidden, pattern des forms `upload`/`generate_link`), même style de bouton.
Contrôle d'accès de la route d'import : **même décorateur/vérification que `upload`/`assign`**.
Si l'URL n'est pas renseignée : aucun des deux boutons (pas de section vide).

### R4 — Service d'import
Nouvelle fonction (dans `app/services/helloasso.py` si la surface le permet, sinon module
frère — décision d'implémentation, surface minimale) :
1. **Résolution URL → formulaire** : `GET /organizations/{org}/forms` paginé → correspondance
   exacte sur le champ `url` du `FormLightModel` ; repli : `formSlug` = dernier segment de
   l'URL collée. Aucun formulaire trouvé → erreur explicite (flash), import avorté, 0 billet.
2. **Récupération des commandes** du formulaire résolu (endpoint per-form, pagination complète).
3. **Filtrage** : on importe les items dont `state == "Processed"` (même pattern que la synchro
   adhésions existante) ; les autres items sont comptés « skippés ». Commandes dont tous les
   items sont skippés → 0 billet créé pour elles.
4. **Mapping 1 item → 1 `TombolaTicket`** :
   - `email` = e-mail de l'utilisateur de l'item s'il existe, sinon e-mail du `payer` ;
     ni l'un ni l'autre → item skippé (compté « sans e-mail ») ;
   - `first_name`/`last_name` depuis l'utilisateur de l'item ou le payer (selon disponibilité) ;
   - `order_ref` = `str(order.id)` ;
   - `ticket_number` = NULL (MD-1) ; `phone` = NULL ; `tombola_id` = tombola courante.
5. **Dédup idempotente au niveau commande** : si un `TombolaTicket` de la tombola porte déjà
   cet `order_ref` → commande entière skippée (comptée « déjà importée »).
6. **Transaction** : tout ou rien — un seul commit à la fin ; erreur API ou imprévue →
   rollback, 0 billet, flash d'erreur.
7. **Résumé flash** : « X billet(s) importé(s), Y commande(s) déjà importée(s),
   Z item(s) skippé(s) (non traités ou sans e-mail) ».

### R5 — Tests (TDD, fichier neuf `tests/unit/test_tombola_helloasso.py`)
Aucun test tombola n'existant, suivre les patterns des autres tests de blueprint
(fixtures `app`, clients bureau/membre du conftest). Mocks obligatoires sur `HelloAssoClient`
(aucun réseau en test). Couverture minimale :
1. migration/colonne : `tombolas.helloasso_url` existe et accepte NULL/valeur ;
2. modale d'édition : champ présent ; POST `edit` enregistre l'URL ; chaîne vide → NULL ;
3. detail : boutons présents seulement si URL renseignée (les deux sens) ;
4. import — chemin heureux (payload fixture : 2 commandes, items Processed + user/payer) :
   champs des billets créés (email fallback payer, order_ref = id commande, ticket_number NULL) ;
5. import — dédup : second import identique → 0 nouveau billet, compteur « déjà importée » ;
6. import — item non Processed et item sans e-mail (ni user ni payer) skippés et comptés ;
7. import — URL inconnue (aucun formulaire ne matche) : flash erreur, 0 billet ;
8. import — accès : un membre non bureau (et un anonyme) ne peut pas importer
   (même comportement que `upload`) ;
9. non-régression : `assign` numérote les billets importés (ticket_number NULL → attribués),
   le tirage existant reste possible ; l'upload CSV ne change pas de comportement.

### R6 — Pas de synchronisation automatique
Aucune tâche beat/Celery nouvelle, aucun watermark : « pas de backfill » (décision D3,
spec mère) visait la synchro auto ; l'import tombola est une action explicite du bureau
sur toute la formulaire configuré, idempotente via la dédup R4.5. Le polling adhésions
existant n'est pas modifié.

## 4. Micro-décisions (MD)

- **MD-1 `ticket_number` = NULL à l'import** → numérotation via la route `assign` existante
  avant tirage (elle ne remplit que les NULL ; billets importés tirables au sort). Évite les
  collisions avec les billets CSV déjà numérotés.
- **MD-2 dédup au niveau commande par `order_ref`**, pas de nouvelle colonne ;
  1 item = 1 billet (pas de `quantity` dans le schéma OrderItem — vérifié swagger).
- **MD-3 discovery = URL saisie par le bureau** (stockée), résolue via `GET /forms`
  (match `url` puis `formSlug`) — pas de découverte automatique « du » formulaire tombola
  (plusieurs formulaires possibles ; c'est le bureau qui choisit). La spec mère autorise
  explicitement cette voie.
- **MD-4 filtre items = `state == "Processed"`** (même pattern que la synchro adhésions).
- **MD-5 UI = duplication stricte des patterns voisins** (champ de la modale existante,
  boutons outline btn-sm + icônes bi, form POST + csrf). Pas de maquette séparée : ajout
  d'éléments sur écrans existants sans décision de design ; vérification visuelle par la
  persona QA sur instance jetable avant prod (comme le lot lien+filtre).
- **MD-6 emplacement du code service** : au choix de l'implémentation (extension de
  `helloasso.py` ou module frère), contrainte = réutiliser `HelloAssoClient` + la couche
  token, surface minimale.

## 5. Non-objectifs (ce lot)

- Polling/webhooks/checkout/cash-out tombola (P6 exclu — spec mère).
- Modification de l'upload CSV existant : son comportement « supprimer tous les billets puis
  réinsérer » est conservé tel quel. **Risque documenté** : un ré-upload CSV après un import
  HelloAsso remplace les billets importés. Non traité ici (le bureau garde le contrôle ;
  l'import est idempotent et re-faisable après un ré-upload).
- Numérotation des billets à l'import (MD-1), rapprochement paiement, lien billet↔membre
  (l'email seul fait foi), dons (P3 = lot séparé), CERFA.
- Suppression unitaire d'un billet importé (n'existe pas dans le blueprint ; la dédup +
  l'idempotence rendent le cas limite acceptable en v1).

## 6. Vérification attendue

1. TDD strict : tests R5 écrits d'abord (rouges), puis implémentation R1→R4 (verts).
2. `ruff check` + `ruff format` propres.
3. Suite complète en foreground (extraction ANCRÉE des URL du conftest — le point final du
   message d'erreur ne doit pas s'accrocher à l'URL : `55440/[a-z_]+`, `56380/[0-9]+`,
   vérifier `REDIS` se termine par `/0`) : toute la suite verte, compte rapporté.
4. QA persona sur instance jetable (après run) : saisie + enregistrement de l'URL, boutons
   affichés/masqués selon l'URL, clic « Importer » sans credentials HelloAsso configurés →
   flash d'erreur gracieuse (pas de 500, pas de crash), non-régression upload/assign/tirage.
5. Prod (après déploiement, tour user) : le bureau clique « Importer » sur la vraie tombola →
   résumé flash ; vérifier en base le nombre de billets, `order_ref`, `ticket_number` NULL ;
   `assign` + tirage toujours fonctionnels. Action additive et idempotente.
