# assoportail

Portail de gestion associative complet, développé avec Flask. Conçu pour les associations qui souhaitent gérer leurs adhérents, événements, finances, bénévoles, parc matériel et communications externes depuis une seule interface auto-hébergée.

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

- **Python 3.13**, Flask 3.1, SQLAlchemy 2.0, Alembic
- **PostgreSQL 19**, Redis 7, Celery 5 (tâches asynchrones + scheduler)
- **Gunicorn** derrière Docker ; WeasyPrint pour la génération PDF
- **Bootstrap 5**, templates Jinja2, JS vanilla (compatible CSP, aucun handler inline)
- Tests : pytest + client de test Flask (PostgreSQL uniquement, pas de mocks)

## Prérequis

### Environnement d'exécution

- Docker et Docker Compose
- Un domaine avec HTTPS (Talisman impose HTTPS en production)

### Services externes

| Service | Usage | Configuration |
|---------|-------|---------------|
| **Google Workspace** | Intégration Gmail, stockage Google Drive | OAuth2 — déposer `credentials.json` via l'interface admin |
| **Meta** (Facebook / Instagram) | Publication réseaux sociaux | App ID + Secret Meta for Developers |
| **LinkedIn** | Publication réseaux sociaux | Client ID + Secret OAuth2 depuis LinkedIn Developer Portal |
| **Serveur SMTP** | Emails de création de compte et notifications | N'importe quel relay SMTP (mot de passe app Gmail, SendGrid…) |
| **Clés VAPID** | Notifications push PWA | À générer une fois avec `pywebpush` (voir ci-dessous) |

Tous les services externes sont optionnels — l'application fonctionne sans eux, les modules concernés deviennent simplement indisponibles.

## Démarrage rapide

### 1. Cloner et configurer

```bash
git clone https://github.com/Des-Lumieres-dans-Les-Yeux/Assoportail.git
cd assoportail
cp .env.example .env
```

Éditer `.env` — au minimum renseigner les secrets et les identifiants de base de données (voir [Variables d'environnement](#variables-denvironnement)).

### 2. Générer les clés VAPID (optionnel, pour les notifications push)

```bash
python -c "
from py_vapid import Vapid
from py_vapid.utils import b64urlencode
from cryptography.hazmat.primitives import serialization as s
v = Vapid()
v.generate_keys()
pub = v.public_key.public_bytes(s.Encoding.X962, s.PublicFormat.UncompressedPoint)
print('VAPID_PUBLIC_KEY =', b64urlencode(pub))
print('VAPID_PRIVATE_KEY_PEM =', v.private_pem().decode().strip().replace(chr(10), chr(92) + 'n'))
"
```

### 3. Démarrer les services

```bash
docker compose up -d
```

Le premier démarrage applique les migrations automatiquement. Le compte administrateur est créé à partir de `ADMIN_EMAIL` / `ADMIN_PASSWORD` dans `.env`.

### 4. Ouvrir l'application

Accéder à `http://localhost:${APP_PORT}` (port par défaut : `8000`). `APP_BIND_ADDRESS` (défaut `0.0.0.0`) choisit l'interface d'écoute : mettre `127.0.0.1` si le reverse proxy est sur la même machine.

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

Copier `.env.example` vers `.env` et renseigner les valeurs. Les champs obligatoires sont marqués **\***.

### Application principale

| Variable | Description | Défaut |
|----------|-------------|--------|
| `APP_CONFIG` | `prod` ou `dev` | `prod` |
| `SECRET_KEY` **\*** | Clé de signature des sessions Flask | — |
| `WTF_CSRF_SECRET_KEY` **\*** | Clé de signature des tokens CSRF | — |
| `TALISMAN_FORCE_HTTPS` | Redirection HTTP vers HTTPS | `true` |
| `WORDPRESS_URL` | Origine iframe autorisée pour la vitrine | — |

### Base de données

| Variable | Description |
|----------|-------------|
| `DATABASE_URL` **\*** | `postgresql://user:pass@db:5432/dbname` |
| `POSTGRES_USER` **\*** | Utilisateur PostgreSQL (Docker Compose) |
| `POSTGRES_PASSWORD` **\*** | Mot de passe PostgreSQL (Docker Compose) |
| `POSTGRES_DB` **\*** | Nom de la base de données (Docker Compose) |

### Redis / Celery

| Variable | Description |
|----------|-------------|
| `REDIS_URL` **\*** | `redis://:password@redis:6379/0` |
| `REDIS_PASSWORD` | Mot de passe AUTH Redis |
| `TASK_BASE_URL` **\*** | Origine du portail pour les URLs construites par les workers Celery (ex. `https://portail.deslumieresdanslesyeux.fr`). Sans cette variable, les liens dans les emails pointent vers `http://localhost`. |
| `LINKS_EXTERNAL_URL` | Origine publique pour les liens envoyés à des utilisateurs externes : formulaire de feedback (livre d'or), signalement de panne, confirmation bénévole. Permet d'utiliser un sous-domaine dédié (ex. `https://demande.deslumieresdanslesyeux.fr`) distinct du portail interne. Si non renseigné, utilise `TASK_BASE_URL`. |

### Google OAuth2

| Variable | Description |
|----------|-------------|
| `GOOGLE_SHARED_DRIVE_ID` | ID du Drive partagé Google pour le stockage |
| `ENCRYPTION_KEYS` | Clés Fernet séparées par virgules pour le chiffrement des tokens OAuth |

### Uploads de fichiers

| Variable | Défaut |
|----------|--------|
| `UPLOAD_FOLDER` | `/data/uploads` |
| `MAX_UPLOAD_PHOTO` | `10485760` (10 Mo) |
| `MAX_UPLOAD_VIDEO` | `52428800` (50 Mo) |
| `MAX_UPLOAD_VOLUNTEER_VIDEO` | `52428800` (50 Mo — vidéos envoyées via le portail bénévole ; la requête de cette route est plafonnée à ce quota + 1 Mo, indépendamment de `MAX_CONTENT_LENGTH`) |
| `MAX_UPLOAD_DOCUMENT` | `20971520` (20 Mo) |
| `MAX_UPLOAD_TOMBOLA_VIDEO` | `1073741824` (1 Go) |
| `MAX_CONTENT_LENGTH` | `1073741824` (1 Go — plafond du corps de requête) |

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
| `SOCIAL_IMAGE_QUALITY` | Qualité JPEG 1-95 (défaut : `85`) |
| `SOCIAL_MAX_IMAGES_PER_POST` | Nombre maximum d'images par publication |

### Mailing

| Variable | Description |
|----------|-------------|
| `MAILING_RATE_LIMIT` | Emails envoyés par **heure** (0 = sans limite) |
| `MAILING_BATCH_SIZE` | Emails envoyés par lot avant de reprogrammer la tâche (défaut 10) |
| `MAILING_POLL_INTERVAL` | Intervalle de polling Celery (secondes) |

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
| `ADMIN_PASSWORD` **\*** | Mot de passe du premier compte admin |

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

```bash
pip install -r requirements.txt
cp .env.example .env   # définir APP_CONFIG=dev, pointer vers PostgreSQL et Redis locaux
flask db upgrade
flask run
```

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

## Structure du projet

```
app/
  blueprints/        # Un sous-paquet par module fonctionnel (17 au total)
  models/            # Modèles ORM SQLAlchemy
  services/          # Logique métier (import/export CSV, géocodage, mailing, push…)
  static/            # JS, CSS, images
  templates/         # Templates Jinja2 (base.html + par blueprint)
  extensions.py      # Extensions Flask (db, login, csrf, limiter, celery…)
  __init__.py        # Application factory
migrations/
  versions/          # 31 fichiers de migration Alembic
tests/
  unit/
  integration/
docker-compose.yml   # 5 services : app, worker, beat, db, redis
```

## Licence

[GNU Affero General Public License v3.0](LICENSE)
