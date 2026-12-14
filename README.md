# assoportail

Portail de gestion associative complet, développé avec Flask. Conçu pour les associations qui souhaitent gérer leurs adhérents, événements, finances, bénévoles, parc matériel et communications externes depuis une seule interface auto-hébergée.

## Contexte

Assoportail est né au sein de l'association [Des Lumières Dans Les Yeux](https://github.com/Des-Lumieres-dans-Les-Yeux), qui installe des flippers dans des centres de soins accueillant des patients : le portail centralise les événements d'installation, le parc de machines, les centres partenaires, les adhérents et bénévoles, la trésorerie et la communication. Il reste volontairement générique et peut servir à d'autres associations.

- **Auto-hébergé** : la base de données et les fichiers déposés restent sur votre serveur. Les intégrations externes (Google, Meta, LinkedIn, SMTP) ne sont actives que si vous les configurez. Le navigateur charge en revanche certaines ressources front depuis des CDN (jsdelivr, unpkg) et des tuiles de carte OpenStreetMap.
- **Interface en français** (le code et les commentaires sont en anglais).
- **Licence AGPL-3.0** : libre d'utilisation et de modification ; si vous modifiez le code et le proposez en ligne à des utilisateurs, vous devez publier vos modifications sous la même licence.

## Fonctionnalités

| Module | Description |
|--------|-------------|
| **Tableau de bord** | KPIs, fil d'activité, prochains événements, tâches ouvertes, alertes |
| **Adhérents** | Registre des membres, suivi bénévoles, import/export CSV, purge RGPD, attestations |
| **Événements** | Création, participants, créneaux, dépenses, justificatifs, réconciliation caisse |
| **Machines** | Inventaire matériel, suivi des installations par lieu, historique maintenance |
| **Centres** | Gestion des lieux partenaires, signalement pannes, formulaire de retour public |
| **Trésorerie** | Transactions, catégorisation des dépenses, reporting CERFA, config association |
| **Tâches** | Tableau de tâches, assignation, statut, sources liées aux événements et pannes |
| **Réunions** | Comptes rendus, ordres du jour, PV, création de tâches |
| **Mailing** | Campagnes email, sélection des destinataires, envoi cadencé (rate limiting) |
| **Boîte mail** | Intégration Gmail, règles de triage automatique, compteur non-lus |
| **Réseaux sociaux** | Publication Facebook, Instagram, LinkedIn, WordPress avec optimisation image |
| **Documents** | Galerie de fichiers, uploads (photos, vidéos, justificatifs) par entité |
| **Tombola** | Gestion de tombola, consultation de billets, uploads médias, tirage au sort |
| **Sondages** | Création de votes et enquêtes |
| **Notifications push** | Abonnements Web Push (PWA) et envoi |
| **Vitrine** | Page publique de présentation de l'association |
| **Authentification** | Connexion, 2FA (TOTP), réinitialisation mot de passe, gestion des comptes |

## Aperçu

| Tableau de bord | Galerie & Documents |
|:-:|:-:|
| ![Tableau de bord](screenshots/dashboard.png) | ![Galerie](screenshots/gallery.jpg) |

| Publications sociales |
|:-:|
| ![Publications sociales](screenshots/social.png) |

## Stack technique

- **Python 3.15** (image Docker ; 3.13 minimum pour le développement local), Flask 3.1, SQLAlchemy 2.0, Alembic
- **PostgreSQL 19**, Redis 7, Celery 5 (tâches asynchrones + scheduler)
- **Gunicorn** derrière Docker ; WeasyPrint et LibreOffice (embarqué dans l'image) pour la génération de documents (PDF, reçus CERFA)
- **Bootstrap 5**, templates Jinja2, htmx, JS vanilla (compatible CSP, aucun handler inline)
- Tests : pytest + client de test Flask (PostgreSQL uniquement, pas de mocks)

## Prérequis

### Pour l'héberger

- **Docker et Docker Compose** (v2). Le `docker-compose.yml` lance 5 services : `app` (Gunicorn), `worker` (Celery), `beat` (planificateur Celery), `db` (PostgreSQL) et `redis`. Les limites de ressources qu'il définit totalisent environ 2,5 Go de RAM : prévoyez un serveur ou une VM en rapport.
- **Un nom de domaine et un reverse proxy HTTPS** (Nginx Proxy Manager, Caddy, nginx…). Le conteneur `app` expose uniquement du HTTP sur le port 8000 ; la terminaison TLS n'est **pas** fournie par le `docker-compose.yml`. Les cookies de session sont marqués `Secure` : en dehors d'un test sur `localhost`, l'accès doit se faire en HTTPS.
- Quelques minutes pour renseigner le fichier `.env` (voir plus bas : certains secrets sont obligatoires).

### Pour le développer

- Python 3.13+, ainsi que PostgreSQL et Redis. Le fichier `docker-compose.dev.yml` fournit les deux derniers (voir [Développement](#développement)).

### Services externes (tous optionnels)

| Service | Usage | Configuration |
|---------|-------|---------------|
| **Google Workspace** | Intégration Gmail, stockage Google Drive | OAuth2 — déposer `credentials.json` depuis l'interface (page `/mailbox/`) |
| **Meta** (Facebook / Instagram) | Publication réseaux sociaux | App ID + Secret depuis Meta for Developers |
| **LinkedIn** | Publication réseaux sociaux | Client ID + Secret OAuth2 depuis le LinkedIn Developer Portal |
| **WordPress** | Publication d'articles | Saisi depuis l'interface (`/social/accounts`) : URL du site, identifiant, mot de passe d'application |
| **Serveur SMTP** | Emails de création de compte et notifications | N'importe quel relais SMTP (mot de passe d'application Gmail, SendGrid…) |
| **Clés VAPID** | Notifications push PWA | À générer une fois avec `flask vapid-keys` (voir ci-dessous) |

L'application fonctionne sans ces services : les modules concernés deviennent simplement indisponibles.

## Démarrage rapide

### 1. Cloner et préparer la configuration

```bash
git clone https://github.com/Des-Lumieres-dans-Les-Yeux/Assoportail.git
cd Assoportail
cp .env.example .env
```

### 2. Renseigner le `.env`

En production (`APP_CONFIG=prod`, valeur par défaut), l'application **refuse de démarrer** tant que `SECRET_KEY`, `WTF_CSRF_SECRET_KEY`, `ENCRYPTION_KEYS`, `REDIS_PASSWORD` et `ADMIN_PASSWORD` portent encore les valeurs d'exemple de `.env.example` (ou sont vides). À renseigner au minimum :

| Variable | Comment la produire |
|----------|---------------------|
| `SECRET_KEY` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `WTF_CSRF_SECRET_KEY` | idem, une valeur différente |
| `ENCRYPTION_KEYS` | `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` (nécessite le paquet `cryptography`) |
| `REDIS_PASSWORD` | `python -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `POSTGRES_PASSWORD` | un mot de passe robuste de votre choix |
| `ADMIN_EMAIL` / `ADMIN_PASSWORD` | identifiants du premier compte administrateur (le mot de passe ne doit pas rester `change-me-immediately`) |
| `TASK_BASE_URL` | l'adresse publique du portail, ex. `https://portail.mon-asso.fr` (sans elle, les liens dans les emails pointent vers `http://localhost`) |

`DATABASE_URL` et `REDIS_URL` sont reconstruits par Docker Compose à partir de `POSTGRES_*` et `REDIS_PASSWORD`. La liste complète des variables est dans [Variables d'environnement](#variables-denvironnement).

> **Conservez précieusement `ENCRYPTION_KEYS`** (et sauvegardez le `.env`) : cette clé chiffre les jetons OAuth stockés en base. Perdue, ils deviennent illisibles.

### 3. Démarrer les services

```bash
docker compose up -d
```

Le premier démarrage construit les images, applique les migrations de base de données (`flask db upgrade`) et crée le compte administrateur à partir de `ADMIN_EMAIL` / `ADMIN_PASSWORD` (`flask seed-admin`). Ce compte a le rôle « bureau » et doit **changer son mot de passe à la première connexion**.

### 4. Ouvrir l'application

Accéder à `http://localhost:${APP_PORT}` (port par défaut : `8000`).

- Pour un **simple essai en local** sans HTTPS, laisser `TALISMAN_FORCE_HTTPS=false` (valeur de `.env.example`).
- Pour une **vraie mise en ligne**, placer un reverse proxy HTTPS devant l'application et passer `TALISMAN_FORCE_HTTPS=true` (valeur par défaut du code en production).
- `APP_BIND_ADDRESS` (défaut `127.0.0.1`) choisit l'interface sur laquelle le port est publié : seul un reverse proxy sur la même machine atteint l'application. Docker publie les ports en contournant UFW : n'utilisez `0.0.0.0` qu'avec un pare-feu dans la chaîne `DOCKER-USER`. Proxy sur une autre machine : IP LAN du serveur ; proxy dans un conteneur qui vise l'hôte : IP de la passerelle Docker (ex. `172.17.0.1`) ou IP LAN.
- Un point de contrôle `/health` (base de données et Redis) est disponible ; il n'accepte que les requêtes provenant d'une adresse privée.

### 5. Premiers pas dans l'interface

1. Se connecter avec le compte administrateur et choisir un nouveau mot de passe.
2. Renseigner SMTP dans le `.env` si vous voulez que le portail envoie des emails de création de compte, puis créer les comptes des autres membres du bureau.
3. Activer les intégrations dont vous avez besoin : déposer `credentials.json` (Google) sur `/mailbox/`, ajouter un site WordPress sur `/social/accounts`, renseigner les identifiants Meta / LinkedIn dans le `.env`.
4. (Optionnel) Générer les clés VAPID pour les notifications push :

   ```bash
   docker compose exec app flask vapid-keys
   ```

   Copier les trois lignes affichées dans le `.env`, puis relancer avec `docker compose up -d`.

## Mise en production

- **Reverse proxy** : faites pointer votre domaine vers le port de l'application (8000 par défaut) et terminez TLS sur le proxy. Par défaut le port n'est publié que sur `127.0.0.1` (`APP_BIND_ADDRESS`) : adaptez-le si le proxy est ailleurs.
- **Limites de taille des requêtes** : `MAX_CONTENT_LENGTH` vaut 1 Go pour permettre l'envoi de vidéos de tombola par le bureau ; il ne s'applique qu'aux comptes connectés. Les requêtes anonymes sont plafonnées par l'application elle-même à `PUBLIC_MAX_CONTENT_LENGTH` (22 Mo par défaut). Côté proxy (défense en profondeur), gardez une limite basse (par exemple 50 Mo) par défaut, et ne relevez-la (par exemple `client_max_body_size 1100m;` avec Nginx) que pour `/tombola/<id>/media`. Les routes publiques (`/tombola/p/`, `/centers/feedback/`, `/machines/breakdown/`) doivent rester à la limite basse. Si vous augmentez `MAX_UPLOAD_VOLUNTEER_VIDEO`, relevez aussi la limite du proxy pour `/events/volunteer/portal/`.
- **Liens publics** : si vous servez les formulaires destinés à des personnes extérieures (retour d'expérience, signalement de panne, confirmation bénévole) sur un sous-domaine dédié, renseignez `LINKS_EXTERNAL_URL`.
- **Sauvegardes** : sauvegardez la base PostgreSQL (`pg_dump`), le volume Docker `uploads` (fichiers déposés) et le fichier `.env`.
- **Mise à jour** : `git pull && docker compose up -d --build`. Les migrations sont appliquées automatiquement au démarrage. Lisez les notes de version avant une montée de version majeure de PostgreSQL (voir ci-dessous).

## Mise à niveau majeure de PostgreSQL

Une image `postgres` ne relit pas les données d'une autre version majeure, et à partir de
la 18 le volume se monte sur `/var/lib/postgresql` (et non plus `/data`). Il faut donc
dumper puis restaurer dans un volume neuf, jamais seulement changer le tag :

1. `docker compose stop app worker beat`, puis `pg_dump -Fc` depuis l'ancienne base
   (`docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > db.dump`).
2. `docker compose stop db`, changer l'image et le montage dans `docker-compose.yml`,
   avec un **nouveau nom de volume** (l'ancien reste intact pour le retour arrière).
3. `docker compose up -d db`, attendre que le vrai serveur écoute, puis
   `pg_restore --no-owner --no-acl --single-transaction -U … -d …` < `db.dump`.
4. Comparer avant/après (lignes par table, valeurs des séquences, index ; les contraintes
   `NOT NULL` ne comptent dans `pg_constraint` qu'à partir de PG 18), puis
   `vacuumdb --analyze-only`, et `docker compose up -d`.

La migration 17 → 19 a été faite avec un script automatisant ces étapes (commits `5cc7d51`
et `164312c`, retiré ensuite). `backups/` est ignoré par git et par Docker : ne jamais l'y mettre.

## Variables d'environnement

Copier `.env.example` vers `.env` et renseigner les valeurs. Les champs obligatoires sont marqués **\***. Docker Compose lit ce fichier pour tous les services.

### Application principale

| Variable | Description | Défaut |
|----------|-------------|--------|
| `APP_CONFIG` | `prod` ou `dev` | `prod` |
| `SECRET_KEY` **\*** | Clé de signature des sessions Flask | — |
| `WTF_CSRF_SECRET_KEY` **\*** | Clé de signature des tokens CSRF | — |
| `TALISMAN_FORCE_HTTPS` | Redirection HTTP vers HTTPS (et HSTS). À `false` uniquement pour un essai local sans reverse proxy | `true` en production (`.env.example` le met à `false` pour l'essai local) |
| `WORDPRESS_URL` | Origine iframe autorisée pour la vitrine | — |

### Base de données

| Variable | Description |
|----------|-------------|
| `DATABASE_URL` **\*** | `postgresql://user:pass@db:5432/dbname` (reconstruit automatiquement par Docker Compose à partir des `POSTGRES_*`) |
| `POSTGRES_USER` **\*** | Utilisateur PostgreSQL (Docker Compose) |
| `POSTGRES_PASSWORD` **\*** | Mot de passe PostgreSQL (Docker Compose) |
| `POSTGRES_DB` **\*** | Nom de la base de données (Docker Compose) |

### Redis / Celery

| Variable | Description |
|----------|-------------|
| `REDIS_URL` **\*** | `redis://:password@redis:6379/0` (reconstruit automatiquement par Docker Compose à partir de `REDIS_PASSWORD`) |
| `REDIS_PASSWORD` **\*** | Mot de passe AUTH Redis (génération : `python -c "import secrets; print(secrets.token_urlsafe(32))"`). Refusé en production s'il vaut `changeme` |
| `TASK_BASE_URL` **\*** | Origine du portail pour les URLs construites par les workers Celery (ex. `https://portail.deslumieresdanslesyeux.fr`). Sans cette variable, les liens dans les emails pointent vers `http://localhost`. |
| `LINKS_EXTERNAL_URL` | Origine publique pour les liens envoyés à des utilisateurs externes : formulaire de feedback (livre d'or), signalement de panne, confirmation bénévole. Permet d'utiliser un sous-domaine dédié (ex. `https://demande.deslumieresdanslesyeux.fr`) distinct du portail interne. Si non renseigné, utilise `TASK_BASE_URL`. |

### Chiffrement et Google OAuth2

| Variable | Description |
|----------|-------------|
| `ENCRYPTION_KEYS` **\*** | Clés Fernet séparées par virgules pour le chiffrement des jetons OAuth stockés en base. La première est la clé active, les suivantes servent à déchiffrer lors d'une rotation. Génération : `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` |
| `GOOGLE_SHARED_DRIVE_ID` | ID du Drive partagé Google pour le stockage |
| `GMAIL_POLL_INTERVAL` | Intervalle, en secondes, de relève de la boîte Gmail (défaut `300`) |

### Uploads de fichiers

| Variable | Défaut |
|----------|--------|
| `UPLOAD_FOLDER` | `/data/uploads` |
| `MAX_UPLOAD_PHOTO` | `10485760` (10 Mo) |
| `MAX_UPLOAD_VIDEO` | `52428800` (50 Mo) |
| `MAX_UPLOAD_VOLUNTEER_VIDEO` | `52428800` (50 Mo — vidéos envoyées via le portail bénévole ; la requête de cette route est plafonnée à ce quota + 1 Mo, indépendamment de `MAX_CONTENT_LENGTH`) |
| `MAX_UPLOAD_DOCUMENT` | `20971520` (20 Mo) |
| `MAX_UPLOAD_TOMBOLA_VIDEO` | `1073741824` (1 Go) |
| `MAX_CONTENT_LENGTH` | `1073741824` (1 Go — plafond du corps de requête des comptes connectés) |
| `PUBLIC_MAX_CONTENT_LENGTH` | `23068672` (22 Mo — plafond du corps des requêtes anonymes ; le portail bénévole relève le sien) |

### SMTP

| Variable | Description |
|----------|-------------|
| `SMTP_HOST` | Nom d'hôte du serveur SMTP |
| `SMTP_PORT` | Port SMTP (ex. `587`) |
| `SMTP_USER` | Nom d'utilisateur SMTP |
| `SMTP_PASSWORD` | Mot de passe SMTP ou mot de passe d'application |
| `SMTP_FROM` | Adresse expéditeur |
| `SMTP_USE_TLS` | `true` / `false` |

### Réseaux sociaux

| Variable | Description |
|----------|-------------|
| `FACEBOOK_APP_ID` | App ID Meta |
| `FACEBOOK_APP_SECRET` | App Secret Meta |
| `LINKEDIN_CLIENT_ID` | Client ID OAuth2 LinkedIn |
| `LINKEDIN_CLIENT_SECRET` | Client Secret OAuth2 LinkedIn |
| `LINKEDIN_API_VERSION` | Version mensuelle de l'API REST LinkedIn (`AAAAMM`, défaut `202605`). À mettre à jour si LinkedIn répond `426 Upgrade Required` |
| `SOCIAL_IMAGE_QUALITY` | Qualité JPEG 1-95 (défaut : `85`) |
| `SOCIAL_MAX_IMAGES_PER_POST` | Nombre maximum d'images par publication |

### Mailing

| Variable | Description |
|----------|-------------|
| `MAILING_RATE_LIMIT` | Emails envoyés par **heure** (0 = sans limite) |
| `MAILING_BATCH_SIZE` | Emails envoyés par lot avant de reprogrammer la tâche (défaut 10) |

### Notifications push (VAPID)

| Variable | Description |
|----------|-------------|
| `VAPID_PUBLIC_KEY` | Clé publique VAPID (base64url) |
| `VAPID_PRIVATE_KEY_PEM` | Clé privée VAPID (format PEM) |
| `VAPID_CLAIMS_EMAIL` | Email de contact inclus dans les en-têtes push |

### Compte administrateur initial

| Variable | Description |
|----------|-------------|
| `ADMIN_EMAIL` **\*** | Adresse email du premier compte admin |
| `ADMIN_PASSWORD` **\*** | Mot de passe du premier compte admin (refusé en production s'il vaut `change-me-immediately`). Le compte est créé une seule fois et doit changer son mot de passe à la première connexion |

### Déploiement (Docker)

| Variable | Description | Défaut |
|----------|-------------|--------|
| `APP_PORT` | Port publié sur la machine hôte | `8000` |
| `APP_BIND_ADDRESS` | Interface sur laquelle le port est publié (IP LAN ou passerelle Docker si le reverse proxy n'est pas sur l'hôte) | `127.0.0.1` |
| `GUNICORN_WORKERS` | Nombre de processus Gunicorn | `4` |
| `GUNICORN_THREADS` | Threads par processus | `4` |
| `DB_POOL_SIZE` | Taille du pool de connexions à PostgreSQL | `10` |

## API REST v1

Le portail expose une API REST versionnée (`/api/v1`) authentifiée par token Bearer, documentée en OpenAPI 3.

### Générer un token

```bash
flask api-token --email utilisateur@domaine.fr --name "GitHub Actions" --expires-days 365
```

Le token est affiché **une seule fois** en clair. Exemple de sortie :

```
Token créé avec succès.
  Utilisateur : Alice Dupont <alice@domaine.fr>
  Libellé     : GitHub Actions
  Préfixe     : dldly_abc12x
  Expiration  : 2027-06-14 12:00 UTC

⚠️  Token (affiché UNE SEULE FOIS — ne sera plus jamais visible) :
  dldly_<chaîne base64url de 32 octets>
```

### Authentification

Toutes les requêtes API doivent porter l'en-tête :

```
Authorization: Bearer <token>
```

### Documentation interactive (Swagger UI)

Accessible sur `/api/docs/swagger/` (CDN jsdelivr.net, déjà autorisé par la CSP).
Le schéma JSON brut est disponible sur `/api/docs/openapi.json`.

### Endpoints disponibles (v1)

| Méthode | Chemin | Description |
|---------|--------|-------------|
| `GET`  | `/api/v1/events` | Liste paginée (filtres : `status`, `date_from`, `date_to`, `limit`, `offset`) |
| `POST` | `/api/v1/events` | Crée un événement (avec créneaux et dates optionnels) |
| `GET`  | `/api/v1/events/{id}` | Détail d'un événement (créneaux + bénévoles confirmés) |
| `POST` | `/api/v1/events/{id}/slots` | Ajoute un créneau horaire |
| `GET`  | `/api/v1/events/{id}/volunteers` | Liste des bénévoles |
| `POST` | `/api/v1/events/{id}/volunteers` | Inscrit un bénévole (idempotent sur l'email) |
| `PUT`  | `/api/v1/events/{id}/slots/{slot_id}/availability` | Déclare/met à jour la disponibilité d'un bénévole |

Tous les endpoints exigent la permission `events`.

### Exemple curl — créer un événement

```bash
curl -s -X POST https://portail.exemple.fr/api/v1/events \
  -H "Authorization: Bearer dldly_<votre_token>" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Journée installation flipper",
    "event_date": "2026-10-03T09:00:00Z",
    "end_date": "2026-10-03T18:00:00Z",
    "status": "planned",
    "location": "CHU de Reims",
    "slots": [
      {"slot_date": "2026-10-03", "start_time": "09:00", "end_time": "13:00", "label": "Matin"},
      {"slot_date": "2026-10-03", "start_time": "14:00", "end_time": "18:00", "label": "Après-midi"}
    ],
    "dates": ["2026-10-03"]
  }' | jq .
```

## Développement

Le fichier `docker-compose.dev.yml` ne lance que l'infrastructure (PostgreSQL et Redis, accessibles uniquement depuis `127.0.0.1`) ; l'application, le worker et le planificateur tournent directement sur votre machine :

```bash
docker compose -f docker-compose.dev.yml up -d
pip install -r requirements-dev.txt
cp .env.example .env
```

Dans le `.env`, adapter les deux URLs à l'infrastructure de développement (l'APP_CONFIG est déjà positionné sur `dev` par `.flaskenv`) :

```
DATABASE_URL=postgresql://assoportail:devpassword@localhost:5432/assoportail_dev
REDIS_URL=redis://localhost:6379/0
```

Puis, dans trois terminaux :

```bash
flask db upgrade && flask seed-admin && flask run --debug
celery -A app.tasks worker --loglevel=debug
celery -A app.tasks beat --loglevel=debug
```

Le worker et le planificateur ne sont nécessaires que pour tester les tâches de fond (mailing, relève Gmail, rappels, publications planifiées…).

### Lint et tests

```bash
ruff check .
ruff format --check .
pytest
```

La suite de tests utilise une vraie base PostgreSQL. Définir `TEST_DATABASE_URL` dans `.env` si elle diffère de `DATABASE_URL`.

### Conventions de code

- Code Python en anglais, chaînes d'interface en français
- Annotations de type obligatoires sur toutes les signatures de fonctions
- Pas de JS inline dans les templates (CSP : utiliser les attributs `data-*` gérés dans `app/static/js/app.js`)
- Ruff lint + format imposés en CI
- Messages de commit au format [Conventional Commits](https://www.conventionalcommits.org/fr/) (`feat`, `fix`, `docs`, `refactor`, `test`, `chore`, `perf`, `style`, `build`, `ci`) ; la CI le vérifie sur les pull requests. Les commits ne portent pas de mention d'attribution à un outil d'IA (`Co-authored-by: …`, « Generated with … »).

## Contribuer

Les retours, issues et pull requests sont les bienvenus. Pour proposer une modification : ouvrir une issue ou une pull request en décrivant le besoin, faire passer `ruff check .`, `ruff format --check .` et `pytest` (qui requiert une base PostgreSQL, voir ci-dessus), et respecter les conventions ci-dessus.

## Structure du projet

```
app/
  blueprints/        # Un sous-paquet par module fonctionnel (18 au total)
  models/            # Modèles ORM SQLAlchemy
  services/          # Logique métier (import/export CSV, géocodage, mailing, push…)
  static/            # JS, CSS, images
  templates/         # Templates Jinja2 (base.html + par blueprint)
  extensions.py      # Extensions Flask (db, login, csrf, limiter, celery…)
  __init__.py        # Application factory
migrations/
  versions/          # Migrations Alembic
tests/
  unit/
  integration/
docker-compose.yml   # 5 services : app, worker, beat, db, redis
```

## Licence

[GNU Affero General Public License v3.0](LICENSE)
