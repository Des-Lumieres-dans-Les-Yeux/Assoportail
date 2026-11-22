# QA e2e — import perf fixes (spec §1/§2/§3) — 2026-11-22

- URL cible : http://localhost:15437 (stack `assoqa3-*`, Postgres 19, gunicorn gthread, worker celery, sink SMTP local)
- Exécuté le : 2026-11-22 14:20–14:40 CET (13:20–13:40 UTC)
- Dossier de preuves : `specs/e2e/2026-11-22-import-perf/` (screenshots/ + ce rapport)

VERDICT GLOBAL : **FAIL (1 bloquant : [5])**

## Plan contractuel (ré-énoncé)
1. Login admin → dashboard, pas d'erreur, pas de page changement de mdp
2. Dashboard `/` → 200 ; bloc « adhésions expirant bientôt » = EXACTEMENT 2 entrées (Claire Existante, Paul Expire) avec « expire le <date> »
3. Les 2 liens du bloc : href `/members/<entier>`, pas de param `member_id`
4. Clic sur le 1er lien → page détail 200 avec le nom complet du membre
5. Import CSV mixte → 1 flash warning (« claire.existing@assoqa.co » + « ignoré (existe déjà) ») + 1 flash succès « 2 membre(s) importé(s). Un email d'accueil a été envoyé à chacun. »
6. Ré-import du même CSV → 3 flashes warning « ignoré (existe déjà) », 0 flash succès
7. Login membre importé (en attente du steer parent avec le mdp temporaire)

## Comportements

- **[1] Login admin : PASS** (avec écart de fixture documenté)
  - ATTENTION fixture : le fichier `creds-admin.txt` indique l'email `qa-admin@assoqa.test`, mais l'admin réellement semé dans le DB est `qa-admin@assoqa.co` (users.id=1, role=bureau, must_change_password=False, créé 13:17:50 UTC). Le mot de passe du fichier (3 caractères) est le bon.
  - Saisie littérale du fichier (email `.test` + mot de passe) → le formulaire renvoie l'erreur de validation « Adresse email invalide. » (reproduction : le TLD réservé `.test` est rejeté par le validateur `Email()` de WTForms 3.2.2 via email-validator 2.3.0 — « special-use or reserved name » ; le parent a lui-même capturé ce refus dans `login_post.html`).
  - Saisie avec l'email réel du DB (`qa-admin@assoqa.co`) + le mot de passe du fichier → POST soumis depuis le navigateur réel (Referer auto), **redirection vers `/`** (dashboard), titre « 🐴 Tableau de bord — Assoportail », aucune erreur, aucune page de changement de mot de passe.
  - Preuves : `screenshots/01-login-redirect-dashboard.png` ; état JS post-submit (URL `http://localhost:15437/`, titre dashboard) ; ligne DB users.id=1.

- **[2] Dashboard : PASS**
  - `GET /` renvoie **200** (PAS 500) — `performance.getEntriesByType('navigation')[0].responseStatus = 200`.
  - Bloc « adhésions expirant bientôt » : titre exact « **2 adhésions expirantes dans les 30 jours.** » avec **EXACTEMENT 2 entrées** :
    - « **Claire Existante** — expire le **02/12/2026** »
    - « **Paul Expire** — expire le **12/12/2026** »
  - Chaque entrée porte « expire le <date> » au format jj/mm/aaaa ✓.
  - Preuves : extraction JSON DOM (heading + 2 li) ; `screenshots/02-dashboard-expiring-block.png` (vérifiée visuellement : bloc bleu, 2 entrées, noms et dates lisibles).
  - Note d'exécution : le bloc est un `<div class="alert alert-info">` ; l'app.js de l'app auto-fait disparaître les `.alert` après 5 s (info) / 8 s (warning) — toute extraction/capture doit avoir lieu dans les ~5 premières secondes après chargement.

- **[3] Liens détail : PASS**
  - Extrait via JS (`JSON.stringify`) dans le bloc : `{"count": 2, "hrefs": ["/members/2", "/members/3"], "texts": ["Claire Existante", "Paul Expire"], "member_id_param": false, "shape_ok": true}`.
  - Les 2 href sont de la forme `/members/<entier>` ; **aucun paramètre `member_id`** dans les href (regex `^/members/\d+$` OK sur les 2).

- **[4] Page détail : PASS**
  - Clic sur le 1er lien du bloc (le `a[href^="/members/"]` du `<ul>` du bloc) → navigation vers `http://localhost:15437/members/2`.
  - HTTP **200** (Performance API) ; titre « 🐴 Claire Existante — Membres — Assoportail » ; le corps de page affiche le nom complet « **Claire Existante** » (+ email claire.existing@assoqa.co, Rôle Membre, Statut Actif) — correspond à l'entrée du bloc (user id 2).
  - Preuves : `screenshots/04-member-detail-claire.png` ; extraction JS (URL, titre, httpStatus, has_claire).

- **[5] Import CSV mixte : FAIL**
  - ATTENTION fixture : le CSV fourni (`csv-mixed.csv`, 14:19) était malformé — l'en-tête a 7 colonnes mais les lignes de données en portaient **8** (ville « Strasbourg » en trop) : la colonne `gender` recevait « Strasbourg », la colonne `role » « femmes »/« hommes » ; de plus `femmes/hommes` ne sont pas des valeurs de l'enum `UserGender` (male/female/other/not_specified). Résultat de la 1ʳᵉ soumission : 3 flashes danger « Ligne 2/3/4 : rôle invalide … (member ou bureau attendu). » — 0 création (validation de l'app correcte). Le fixture a été corrigé sur place (ville fusionnée dans `address`, `female`/`male`) et ré-importé.
  - 2ᵉ soumission (fixture corrigé) : le POST crée bien les 2 nouveaux membres (DB : `nadia.qa1@assoqa.co` id=4 et `omar.qa2@assoqa.co` id=5, role=member, must_change_password=**True**, created_at 13:32:37 UTC) — puis le handler **crash après le commit** : `POST /members/import` répond **500 Internal Server Error**, sans flash et sans redirection.
  - Traceback (gunicorn, `screenshots/05-import-500-gunicorn-traceback.txt`) : `app/blueprints/members/routes.py:444 → send_welcome_email_task.delay(user.id, temp_password) → kombu … pyamqp … ConnectionRefusedError [Errno 111] Connection refused → kombu.exceptions.OperationalError`.
  - Racine : `send_welcome_email_task` est décoré `@shared_task` ; l'app Celery (broker Redis via `REDIS_URL`, `app/tasks/__init__.py`) est créé avec le défaut `set_as_current=True` → « app courante » **par thread** ; dans le processus web (gunicorn gthread, requêtes servies par des threads ≠ celui qui a importé `app.tasks`), le `shared_task` se lie à l'app placeholder `<Celery default>` (broker_url=None → broker par défaut **amqp://localhost:5672**, qui n'existe pas dans la stack). Prouvé dans le conteneur : import du module dans un second thread → `task.app = <Celery default>`, `broker_url = None` (le worker `celery -A app.tasks` n'a pas ce problème, il utilise l'app explicite).
  - Conséquences observées : **aucun flash affiché** (ni le warning « ignoré » ni le succès — le 500 empêche la redirection ; pas de flash résiduel non plus au GET suivant), **aucun email d'accueil envoyé** (tâche jamais en file, worker sans trace d'exécution), mots de passe temporaires générés puis **perdus** (non persistés).
  - Attendu du contrat : 1 flash warning + 1 flash succès. Constaté : 500, 0 flash. → **FAIL avec reproduction** (reproductible : tout import créant ≥1 membre fait 500 dans le processus web).
  - Ce qui a pourtant marché dans le chemin §2/§3 : parsing, pré-rechargement d'existants en une requête (claire détectée), création des Users, hachage bcrypt (pool threads — terminé avant le crash), commit unique, `must_change_password=True`.

- **[6] Ré-import du même CSV : PASS**
  - Ré-upload du même fichier corrigé (CPD `DOM.setFileInputFiles` sur `#member-csv-file`, soumission auto via `data-auto-submit`) : **3 flashes warning** exactement :
    - « **claire.existing@assoqa.co** » ignoré (existe déjà).
    - « **nadia.qa1@assoqa.co** » ignoré (existe déjà).
    - « **omar.qa2@assoqa.co** » ignoré (existe déjà).
  - **Aucun flash succès** (0 création — DB toujours 5 users), pas de 500 (aucun `.delay()` appelé : 0 pending). Traitement < 1 s (constaté « settled after 0.1 s » — cohérent avec le fix §2 : une seule requête `IN`, pas de N+1, pas de hachage).
  - Preuves : extraction JS des 3 flashes (`alert-warning` ×3, 0 `alert-success`) ; `screenshots/06-reimport-3-warnings.png` (vérifiée visuellement : 3 bannières jaunes au texte exact, en-tête « Membres (5) », pas de bannière verte) ; requête DB (count=5).

- **[7] Login membre importé : BLOQUÉ (en attente du steer parent)**
  - STOP après l'étape 6 conformément au plan. En attente des crédas (email + mot de passe temporaire) envoyées par le parent.
  - **Avertissement au parent** : le mot de passe temporaire d'un membre importé **n'existera pas dans le sink SMTP** — les emails d'accueil n'ont jamais été envoyés (500 en [5], tâche jamais en file). Pour [7], le parent devra fournir les crédas autrement (ex. : « Réinitialiser le MDP » depuis la page détail d'un membre importé — un email contenant le nouveau mdp temporaire partira au sink — ou un ré-import après suppression, ou un correctif broker + ré-import).

## Blocants
1. **[5] Import membres : 500 après commit** — `send_welcome_email_task.delay()` publié vers un broker AMQP inexistant (tâche `shared_task` liée à l'app Celery placeholder, broker par défaut `amqp://localhost:5672`) au lieu du broker Redis configuré. Le résultat utilisateur : import « réussi » en base mais page d'erreur, aucun flash, aucun email d'accueil. Correctif attendu (à trancher par le parent) : appeler `celery_app.set_default()` dans `make_celery()` (app courante pour tous les threads du processus web) ou décorer les tâches avec l'app explicite (`@celery.task`) plutôt que `@shared_task`.

## Console / anomalies
- Console JS : aucune exception observée sur les pages testées (toutes les évaluations JS réussies ; sous-ressources toutes 200/304 — dashboard, détail, membres ; aucun 4xx/5xx resource). Le seul 500 de la session est le POST `/members/import` documenté en [5] (visible dans les logs gunicorn, pas dans la console navigateur).
- PWA : le site enregistre un service worker (scope origine) qui reste actif ; aucun impact sur les verdicts (les mutations de page observées en cours de test sont intégralement expliquées par l'auto-dismiss `.alert` de l'app.js après 5 s/8 s, vérifié par instrumentation : 0 fetch, 2 suppressions d'enfants de `<main>` à T+5 s). Les captures du bloc expirations ont donc été faites dans les 5 premières secondes.
- Le bloc « adhésions expirantes » (classe `alert alert-info`) disparaît seul après 5 s — observation UX (l'information n'est plus visible sans reload), hors contrat.
- Le validateur email du login rejette les TLD réservés (`.test`, `.example`, …) — email-validator 2.3.0. Conséquence : si l'admin avait été semé avec l'email `.test` prévu par `ADMIN_EMAIL` du compose, **aucun login UI n'aurait été possible**. Le DB contient en réalité l'admin `.co` (incohérence fixture compose/creds/DB).
- Écart fixture [1] : `creds-admin.txt` pointe vers `qa-admin@assoqa.test` alors que l'admin du DB est `qa-admin@assoqa.co` (le mot de passe du fichier est le bon).
- Hors navigateur (constat, non testable au browser) : logs gunicorn « Using worker: gthread » + 4 workers (corrobore §4) ; conteneur DB `postgres:19-alpine` (corrobore §5).

## Couverture
- Pages/exercées en condition réelle : `/auth/login` (GET + POST ×3), `/` (dashboard GET ×5), `/members/2` (détail), `/members` (liste + formulaire d'import), `POST /members/import` ×3 (CSV malformé, CSV mixte, ré-import).
- Éléments de preuve : 4 captures (01 login→dashboard, 02 dashboard avec le bloc, 04 détail membre, 06 ré-import 3 warnings) + 1 extrait de traceback gunicorn (05) + extraits DOM/JSON via JS (consignés dans ce rapport) + requêtes DB en lecture seule (aucune modification de données hors les 2 users créés par l'import lui-même).
- Non couvert (hors périmètre navigateur) : §4 gunicorn et §5 versions (observations seulement).
- [7] en suspens : dépend du steer parent (et du mode de récupération du mdp temporaire vu le blocant [5]).

## Re-test live post-fix (14:58-15:05)
- Import csv-fresh.csv (2 nouveaux + 1 doublon) : HTTP 200, flash warning «claire.existing@assoqa.co ignoré (existe déjà)» + flash succès «2 membre(s) importé(s). Un email d'accueil a été envoyé à chacun.», PAS de 500.
- Worker celery : 2 tâches tasks.send_welcome_email SUCCEEDED (user_id 7 nadia.qa3, user_id 8 omar.qa4), «Email sent via SMTP» (broker réel, pas le placeholder AMQP).
- DB : users 7/8 créés role=member, must_change_password=t, is_active=t.
- Login membre omar.qa4 avec le mot de passe temporaire du sink SMTP : 302 -> /auth/change-password (auth OK).
- Verdict [5] re-test : PASS. Verdict [7] : PASS.
- Nota QA : le sink SMTP local écrasait les emails mêmes-secondes (fixé : uuid dans le nom) ; worker log conservé ci-dessus comme preuve des 2 envois.
