# Spec : perf/correctifs — import membres, bug dashboard, workers gthread, montée py3.15 / pg19

Date : 2026-11-22 — Statut : brouillon

## Contexte

Profilage réel (stack seedée ~607 membres / 120 événements) : le seul chemin
lourd est l'import CSV membres (~40 s / 100 lignes, dont 73 % = N+1 emails, le
reste bcrypt). Un bug de correctness rend le dashboard en 500. Les workers
gunicorn sync se saturent sur les requêtes longues. Les versions (py3.13,
pg17) montent sans changement de code applicatif.

## Périmètre

- §1 — Bug dashboard 500 (url_for).
- §2 — Import membres : fin du N+1 emails + fin du flush par ligne.
- §3 — Import membres : hachage bcrypt parallélisé.
- §4 — Gunicorn : workers gthread.
- §5 — Versions : dockerfiles → python:3.15-slim ; compose + CI →
  postgres:19-alpine.
- Hors périmètre (l'agent ne tranche pas) : pagination de /members,
  WeasyPrint (cache/offload Celery des certificats), allègement des
  eager-loads du détail événement, blueprints API, déploiement staging
  (l'user pilote — pg_dump/restore pour la migration majeure PG 17 → 19),
  le repo DLDLY-portal (leftover, ne pas toucher).

## §1 Bug dashboard 500

`app/blueprints/dashboard/templates/dashboard/index.html:44` appelle
`url_for('members.detail', member_id=m.user_id)` alors que la route est
`@bp.route("/<int:user_id>")` — `app/blueprints/members/routes.py:490-493`.
`url_for` lève `BuildError` (paramètre de path manquant) → `GET /` renvoie
500 dès qu'un membre récent est présent sur le dashboard. Comportement voulu :
le lien pointe sur le détail du membre — `url_for('members.detail',
user_id=m.user_id)`. Aucune autre logique du dashboard ne change.

## §2 Import membres : une seule requête d'existence

`app/blueprints/members/routes.py:377-431` (`import_csv`) fait par ligne un
`db.select(User).filter_by(email=…)` (N+1 : ~29 s / 100 lignes mesuré) et un
`db.session.flush()` par ligne créée. Comportement voulu :

1. Une **seule** requête de pré-rechargement : les emails existants parmi les
   lignes du CSV (`select(User.email).where(User.email.in_(…))` sur les emails
   distincts du fichier). Les lignes dont l'email existe sont ignorées avec le
   flash « ignoré (existe déjà) » — contenu des flashes inchangé.
2. Les nouveaux `User` sont créés en boucle **sans flush intermédiaire**
   (l'`id` de chaque User, nécessaire à `to_notify`, est disponible après le
   commit final déjà présent à la fin de la fonction).
3. Le commit final unique, les `must_change_password`, les permissions par
   rôle, et le `send_welcome_email_task.delay(uid, pwd)` par nouveau membre
   (uid = id réel, pwd = le mot de passe temporaire de CE membre) sont
   inchangés.

## §3 Import membres : bcrypt parallélisé

`User.set_password` (`app/models/user.py:195-203`) est pur :
`bcrypt.hashpw` + écriture du champ, **aucun accès session** — donc exécutable
hors thread. Comportement voulu : dans `import_csv`, les hachages des nouveaux
membres sont calculés sur un pool de threads (4) — `concurrent.futures.
ThreadPoolExecutor` — avant l'insertion. Résultat : import de 100 lignes
passant de ~10 s de hachage séquentiel à ~2,5-3 s. La correspondance
membre ↔ mot de passe temporaire est strictement préservée (chaque User
reçoit le hash de SON mot de passe ; les emails d'accueil portent le bon mot
de passe). Le coût bcrypt (gensalt cost par défaut) n'est PAS modifié.

## §4 Gunicorn : workers gthread

`docker/entrypoint.sh` lance `gunicorn wsgi:app --workers
"${GUNICORN_WORKERS:-4}"` (workers sync) : une requête longue (import ~40 s,
PDF WeasyPrint ~0,6 s, CERFA/LibreOffice ~60 s — voir le commentaire du
timeout) monopolise un worker entier. Comportement voulu : ajout du flag
`--threads "${GUNICORN_THREADS:-4}"` (workers gthread), le reste de la ligne
(bind, timeout 180, max-requests, jitter, graceful-timeout, access-log)
inchangé, le commentaire sur le timeout CERFA conservé.

## §5 Versions

- `docker/app.dockerfile:1` et `docker/celery.dockerfile:1` :
  `python:3.13-slim` → `python:3.15-slim`.
- `docker-compose.yml` (service db, image `postgres:17-alpine`) →
  `postgres:19-alpine`.
- `.github/workflows/ci.yml` (service postgres `postgres:17-alpine`) →
  `postgres:19-alpine`.
- Pas de changement de pins requirements : la preuve de compatibilité 3.15,
  c'est le build des images (§ Tests). Vérifier qu'aucune autre référence
  `postgres:17` ou `python:3.13` ne subsiste dans le repo (grep).

## Tests

- §1 : avec au moins un membre récent visible, `GET /` (bureau logué) renvoie
  200 et le lien détail du membre pointe sur `/members/<id>` (paramètre
  `user_id`) — le test est ROUGE sur l'arbre courant (500 BuildError) et vert
  après le fix.
- §2 : import de N nouveaux + M existants (même CSV) → N `User` créés,
  M ignorés (les M flashes « ignoré » présents), N emails d'accueil en file
  avec les bons uid ; re-import du même CSV → 0 création, N+M ignorés.
- §3 : après un import de N nouveaux, chaque `User` vérifie `check_password`
  avec SON mot de passe temporaire (pas le mot de passe d'un autre membre) ;
  les tâches d'accueil reçoivent (uid, pwd) correspondants.
- §4 : le script d'entrée contient `--threads` avec l'override
  `GUNICORN_THREADS` ; (vérification par lecture du flag effectif, pas un test
  qui réécrit le script).
- §5 : `docker build -f docker/app.dockerfile` et `docker build
  -f docker/celery.dockerfile` verts sur les pins actuels ; `grep -rn
  "postgres:17\|python:3.13" --exclude-dir=.git` → 0 résultat.
- Recette tests locaux : `TEST_DATABASE_URL` sur un Postgres jetable port
  15432 (5432 est occupé) — ne PAS mettre le DSN en ligne de commande brute
  (redaction Hermes) ; construire le DSN depuis des variables shell. Les ~7
  tests dépendant de Redis/Celery échouent en local pour cause d'environnement
  (les vérifier pré-existants, ne pas les « corriger »).
- TDD : tests rouges avant implémentation. Pas de test tautologique.
- En fin de run : suite complète (`.testenv/bin/python -m pytest -q` avec
  TEST_DATABASE_URL) + `ruff check` ET `ruff format --check` sur les fichiers
  modifiés.

## Hors périmètre (noté, non tranché)

- Pagination de `/members` (607 lignes non paginées, ~150 ms aujourd'hui).
- Certificats WeasyPrint : cache par membre-année ou offload Celery
  (~0,6 s/PDF bloque un worker sync).
- Détail événement (~245 ms) : alléger les 16 `selectinload`.
- Migration staging PG17→19 (pg_dump/restore, one-liners user).
