# Rapport de lot — HelloAsso P2 (synchro planifiée, comptes en attente, watermark)

Date : 2026-12-09 — Dépôt : Assoportail, branche main.
Code : commit **4267b22** (`feat(helloasso): synchro planifiée + comptes en attente + watermark anti-backfill (P2)`, 9 fichiers, +740/−11).
Spec : `specs/2026-12-09-helloasso-integration.md` §5 P2 + décisions §8. Lot précédent : P1 = `edf7f70` (rapport : `specs/2026-12-09-helloasso-p1-rapport.md`).

## Statut

- Implémenté en TDD par run opencode, vérifié indépendamment par l'assistant, revu par revue sécurité indépendante (verdict **approve**, 0 bloquant, 10 non bloquants consignés ci-dessous).
- Push + CI : à venir (push au prochain tour utilisateur ; HEAD poussé = CI surveillée par SHA).
- Prod (VM docker) et staging : toujours sur `985c9b7` — P1 et P2 ne sont déployées nulle part pour l'instant.

## Périmètre livré (3 chantiers, spec §5 P2)

1. **Câblage Celery** — `app.tasks.helloasso_sync` ajouté à la liste `include` de
   `make_celery()` (point critique : la tâche n'était JAMAIS enregistrée côté
   worker) + entrée beat `sync-helloasso-memberships` à 1800.0 s (30 min, choix
   de la spec). La tâche `tasks.sync_helloasso` elle-même est inchangée
   (skip propre sans credentials conservé).
2. **Membre inconnu → compte en attente + email au bureau** — dans
   `sync_helloasso_memberships`, la création automatique passe de
   `is_active=True` à `is_active=False` (compte en attente, nécessaire à la FK
   `Membership.user_id`) ; nouveau `send_new_member_pending_email` (mailer)
   envoyé aux membres du bureau (« Nouveau membre à qualifier — {nom} », lien
   vers la fiche `members.detail`), une seule requête bureau par run, try/except
   par destinataire — un échec d'email ne bloque JAMAIS l'import. Le bureau
   qualifie ensuite (rôle, activation) via la gestion des membres existante ;
   le membre définit son mot de passe via le flux reset (MD-1 : mot de passe
   aléatoire conservé, colonne NOT NULL, compte inactif non connectable).
3. **Watermark anti-backfill** — table ligne unique `helloasso_sync_state`
   (migration **0049**, `down_revision = "0048"`, modèle `HelloAssoSyncState`) :
   `last_order_date` = date de commande MAX des adhésions **importées** (pas
   fetchées), ne recule jamais ; `None` (aucun import) → inchangé. Priorité de
   résolution `from_date` (MD-3) : paramètre explicite > watermark stocké >
   flag `HELLOASSO_SYNC_FROM` (nouveau, date ISO, illisible → warning + défaut)
   > défaut existant now−30 j. La dédup `helloasso_order_id` (unique, existante)
   absorbe tout re-fetch.

Micro-décisions MD-1 à MD-5 : appliquées telles que tranchées dans la consigne
de run (compte en attente sans email d'activation membre ; watermark en base ;
flag config ; beat 30 min fixe ; email au bureau non bloquant). Déviation unique
du run, évaluée et retenue : garde « le watermark ne recule jamais » (un run
avec fenêtre explicite plus ancienne ne fait pas régresser la stored state —
documentée dans le docstring de `_update_sync_watermark`).

## Vérifications (indépendantes, relancées par l'assistant)

- Suite complète : **705 passed, 2 skipped, 0 failed — 6 min 00 s, exit 0**
  (relance indépendante ; le décompte du run coïncide ; les 2 skips sont
  préexistants et documentés). Tests ciblés P2+P1 : 27 passed.
- Ruff (pin CI 0.9.0, `.testenv`) : `check` + `format --check` verts sur les
  8 fichiers Python du lot.
- Probe migration sur base neuve (`assoportail_p2probe`) : chaîne complète
  0001→0049 jouée, `upgrade rc=0`, lignes `0047→0048` et `0048→0049` vues,
  `alembic_version = 0049`, colonnes `helloasso_sync_state` = (id integer NOT
  NULL, last_order_date date NULL, updated_at timestamptz NOT NULL),
  `helloasso_credentials` toujours présent (non-régression P1). Base de sonde
  supprimée après vérification verte — aucun leftover.
- Revue sécurité indépendante (sous-agent, lecture seule) : **approve**,
  0 bloquant, 10 non bloquants (rapport détaillé : revue du diff intégral,
  scan exfiltration 0 commande sortante — 2 faux positifs `nc ` vérifiés,
  PII/secrets, watermark, isolation email, migration, câblage Celery,
  régression P1, qualité des tests). Rapport : voir commentaire non bloquant
  ci-dessous ; fichier de travail `~/.hermes/cache/scratch/asso-p2-review-findings.md`.

## Revue indépendante — 10 commentaires non bloquants

1. **PII en clair dans les logs** de `_notify_bureau_new_members`
   (`bu.email`, `member_email`) alors que `mask_email()` existe (mailer) —
   le pattern « email en clair » est préexistant depuis P1 (log d'import),
   le lot l'étend à 2 sites. P2b : passer par `mask_email`.
   [introduit par le lot, sur pattern préexistant]
2. **Concurrence théorique multi-workers** sur le watermark (read-modify-write
   sans verrou) — dommage borné par la garde `>` et la dédup ; même classe que
   le point P1 n°2 (rotation refresh token) : verrou Redis SETNX si la
   concurrence monte. [introduit par le lot]
3. **Lacunes de couverture tests** : garde anti-régression du watermark non
   exercée (run explicite plus ancien), échec email partiel (1 destinataire
   sur N), `updated_at` avancé non asserté. [introduit par le lot]
4. **Préambule de `_notify_bureau_new_members` hors try/except** : la requête
   bureau et `url_for` sont hors du try par destinataire — un échec DB après
   commit de l'import perdrait les notifications sans retry (comptes déjà
   créés, dédup déjà posée). P2b : engloper ou file persistante.
   [introduit par le lot]
5. **Objets ORM `User` traversant le commit** dans `new_members`
   (expire-on-commit → rechargements implicites sur `user.id`) — stocker l'id
   serait plus léger. [introduit par le lot]
6. **Migration 0049 sans `CHECK (id = 1)`** — cohérent avec 0048 et le pattern
   `google_app_credentials` / `gmail_tokens`. [pattern préexistant]
7. **`updated_at` NOT NULL sans `server_default`** — couvert par le `default=`
   ORM, identique à 0048. Informationnel. [introduit par le lot]
8. **Volume d'emails N × M par run sans digest** — conforme à la spec, mais un
   premier run avec `HELLOASSO_SYNC_FROM` ancien pourrait inonder les bureaux.
   P2b : email récapitulatif par run. [introduit par le lot]
9. **`HELLOASSO_SYNC_FROM` avec offset horaire** : le `strftime` de
   `get_membership_items` (préexistant P1) émet l'heure sans offset — la doc
   du flag annonce « date ISO (AAAA-MM-JJ) » ; normaliser en UTC à la lecture.
   [préexistant, exposé par le lot]
10. **Tests sur Redis réel de test (56380)** pour la purge `helloasso:*` —
    infra de test autorisée par les fixtures, même pattern que P1 ; aucune
    sortie réseau. Informationnel. [introduit par le lot]

Points positifs soulignés par la revue : ordre commit → watermark →
notification (l'import ne peut jamais être défait par un échec email) ;
watermark calculé sur les commandes importées seulement ; minuit du jour
watermark comme fenêtre de reprise (rattrapage des commandes du jour même) ;
tests non tautologiques (relecture DB hors session, capture du paramètre `from`
réellement envoyé à l'API).

## Backlog P2b (durcissement, lot suivant)

Du backlog P1 (rapport P1, toujours ouvert) : allowlist `*.helloasso.com` /
`*.helloasso-sandbox.com` sur `HELLOASSO_BASE_URL` ; TTL du cache dérivé de
`expires_in` ; garde `response.json()` / `data["access_token"]` ; verrou SETNX
sur la rotation du refresh token ; commit isolé de `_persist_refresh_token` ;
piège `alembic_version` du conftest (`DROP TABLE` dans `clean_db`).
Ajouts de la revue P2 : points 1 (mask_email), 3 (couverture tests), 4 (préambule
notification), 5 (stocker user.id), 8 (digest N×M), 9 (normalisation UTC du flag).

## Arbitrages utilisateur EN ATTENTE (reçus 2026-12-09, post-P2)

Deux règles business annoncées par l'utilisateur après le lancement du run P2 —
elles ne invalident pas le lot (le câblage, le watermark et la mécanique
« compte en attente » restent la base) mais conditionnent le P2b/P3 :

1. **Adhésion 2027 = deux options : « membre de soutien » ou « membre actif » ;
   seuls les membres actifs auront un compte portail.** Le P2 actuel crée un
   compte en attente pour TOUTE adhésion importée (items type=Membership) — il
   faudra un filtrage par type. Deux questions posées, sans réponse à ce jour :
   (a) les soutiens sont-ils importés sans compte (FK `Membership.user_id`
   nullable + affichage dédié) ou non importés du tout (resteront dans
   HelloAsso) ? (b) le mapping actif/soutien se fait par libellés d'items
   saisis en portail (aucun hardcode — le code est open source).
2. **Réglages HelloAsso définis dans le portail, rien de hardcodé** (code mis
   en open source) : page bureau pour les réglages — question posée : règles
   métier uniquement (mapping, activation, date de départ ; credentials dans le
   .env serveur) ou tout y compris les credentials (saisie bureau, chiffrage
   MultiFernet en base, pattern `google_app_credentials`).

Ces arbitrages fixent le périmètre du lot suivant ; tant qu'ils ne sont pas tranchés,
le P2b (durcissement) peut avancer sans eux.

## Notes d'exploitation (mise en service, quand décision de déployer)

- Déploiement = rebuild app/worker/beat (code P1+P2) ; migrations 0048+0049
  jouées automatiquement au démarrage (pattern existant).
- `.env` : `HELLOASSO_CLIENT_ID` / `HELLOASSO_CLIENT_SECRET` (back office
  HelloAsso « Mon Compte > Intégration et API » — aucune URL de callback
  requise, flux client_credentials server-to-server, vérifié doc officielle
  2026-12-09) + `HELLOASSO_ORGANIZATION_SLUG` ; optionnel `HELLOASSO_SYNC_FROM`
  = date de mise en service (premier run), puis le watermark prend le relais.
- Le beat tourne toutes les 30 min ; la tâche skippe proprement tant que les
  credentials ne sont pas posés — aucun risque de démarrage avant mise en service.
- D4 (validation live sandbox vs prod lecture seule) : toujours à trancher,
  non bloquant (P1+P2 entièrement mockés en test).