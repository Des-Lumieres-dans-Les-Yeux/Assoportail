#!/usr/bin/env bash
# Migration PostgreSQL 17 -> 19 (dump/restore) pour la stack docker-compose Assoportail.
#
# Pourquoi pas un simple changement d'image : une image postgres 18+ refuse de démarrer sur un
# répertoire de données PG17 ("PostgreSQL data in /var/lib/postgresql/data"), et le volume doit
# désormais être monté sur /var/lib/postgresql (données dans un sous-dossier par version).
# On dumpe donc la base, on démarre PG19 sur un volume NEUF, puis on restaure.
#
# Usage, sur le serveur, depuis le dossier du projet :
#   scripts/migrate_pg17_to_pg19.sh --dry-run   # vérifications seulement, ne modifie rien
#   scripts/migrate_pg17_to_pg19.sh             # migration (demande confirmation)
#   scripts/migrate_pg17_to_pg19.sh --yes       # migration sans confirmation
#
# Déroulé :
#   1. Vérifications : PG17 actif, compose attendu, espace disque. Relevé de référence.
#   2. Arrêt de app/worker/beat (plus d'écritures), pg_dump -Fc, contrôle du dump.
#   3. Arrêt de la base, modification de docker-compose.yml (image 19 + volume neuf pgdata19
#      monté sur /var/lib/postgresql). Copie de l'original : docker-compose.yml.pg17.bak.
#   4. Démarrage PG19, pg_restore (une seule transaction), comparaison avec le relevé de
#      référence (lignes par table, séquences, index, contraintes), ANALYZE.
#   5. Redémarrage de toute la stack.
#
# L'ancien volume (pgdata, données PG17) n'est JAMAIS supprimé ni modifié : il n'est plus
# déclaré dans docker-compose.yml, donc même `docker compose down -v` n'y touche pas.
# À supprimer à la main (`docker volume rm <projet>_pgdata`) une fois la prod validée.
#
# Retour arrière (avant que l'app ait réécrit des données dans PG19) :
#   docker compose stop && cp docker-compose.yml.pg17.bak docker-compose.yml && docker compose up -d

# Les $VAR entre quotes simples (sh -c '...') sont voulus : résolus dans le conteneur db.
# shellcheck disable=SC2016
set -Eeuo pipefail
umask 077 # le dossier de sauvegarde contient toute la base

cd "$(dirname "$0")/.."

COMPOSE_FILE_PATH="docker-compose.yml"
TS="$(date +%Y%m%d-%H%M%S)"
BACKUP_DIR="backups/pg17-$TS"
DRY_RUN=0
ASSUME_YES=0

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --yes) ASSUME_YES=1 ;;
    -h | --help)
      sed -n '2,32p' "$0"
      exit 0
      ;;
    *)
      echo "Option inconnue : $arg (voir --help)" >&2
      exit 2
      ;;
  esac
done

log() { printf '\n\033[1m==> %s\033[0m\n' "$*"; }
die() {
  printf '\n\033[31mERREUR : %s\033[0m\n' "$*" >&2
  exit 1
}
dc() { docker compose "$@"; }

# psql / pg_restore s'exécutent dans le conteneur db, avec ses propres variables
# POSTGRES_USER / POSTGRES_DB (aucun mot de passe ni .env à relire ici).
psql_db() { dc exec -T db sh -c 'exec psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -At'; }

# Relevé comparable avant/après : lignes exactes par table, dernières valeurs des séquences,
# nombre d'index et de contraintes. Trié pour pouvoir être comparé avec diff.
snapshot() {
  psql_db <<'SQL' | LC_ALL=C sort
SELECT format('SELECT %L, count(*) FROM %I.%I', 'rows.' || schemaname || '.' || tablename, schemaname, tablename)
FROM pg_tables WHERE schemaname NOT IN ('pg_catalog', 'information_schema') \gexec
SELECT 'seq.' || schemaname || '.' || sequencename, coalesce(last_value, 0) FROM pg_sequences;
SELECT 'meta.indexes', count(*) FROM pg_indexes WHERE schemaname NOT IN ('pg_catalog', 'information_schema');
-- contype 'n' (NOT NULL) n'est stocké dans pg_constraint qu'à partir de PG18 : à exclure pour comparer 17 et 19.
SELECT 'meta.constraints', count(*) FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND c.contype <> 'n';
SQL
}

on_error() {
  printf '\n\033[31mÉchec ligne %s. Rien n'"'"'a été supprimé : le volume PG17 (pgdata) est intact.\033[0m\n' "$1" >&2
  cat >&2 <<EOF

Pour revenir à PG17 :
  docker compose stop
  [ -f docker-compose.yml.pg17.bak ] && cp docker-compose.yml.pg17.bak docker-compose.yml
  docker compose up -d
Sauvegardes : $BACKUP_DIR
EOF
}
trap 'on_error $LINENO' ERR

# ---------------------------------------------------------------- 1. Vérifications
log "Vérifications"
command -v docker > /dev/null || die "docker introuvable"
dc version > /dev/null 2>&1 || die "'docker compose' (v2) introuvable"
[ -f "$COMPOSE_FILE_PATH" ] || die "lancer le script depuis le dossier du projet"

grep -Eq '^[[:space:]]*image:[[:space:]]*postgres:17-alpine' "$COMPOSE_FILE_PATH" \
  || die "docker-compose.yml n'utilise pas postgres:17-alpine (déjà migré ? fichier modifié ?)"
grep -Eq '^[[:space:]]*-[[:space:]]*pgdata:/var/lib/postgresql/data[[:space:]]*$' "$COMPOSE_FILE_PATH" \
  || die "montage 'pgdata:/var/lib/postgresql/data' introuvable dans docker-compose.yml"
grep -Eq '^[[:space:]]+pgdata:[[:space:]]*$' "$COMPOSE_FILE_PATH" \
  || die "volume 'pgdata:' introuvable dans la section volumes de docker-compose.yml"

SERVER_VERSION="$(dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "SHOW server_version"' | tr -d '\r')" \
  || die "la base n'est pas joignable : 'docker compose up -d db' d'abord"
case "$SERVER_VERSION" in
  17.*) echo "PostgreSQL $SERVER_VERSION en service : OK" ;;
  *) die "PostgreSQL $SERVER_VERSION en service, 17.x attendu" ;;
esac

DB_BYTES="$(psql_db <<< 'SELECT pg_database_size(current_database());' | tr -d '\r')"
AVAIL_KB="$(df -Pk . | awk 'NR==2 {print $4}')"
echo "Taille de la base : $((DB_BYTES / 1024 / 1024)) Mo ; espace libre ici : $((AVAIL_KB / 1024)) Mo"
[ "$((AVAIL_KB * 1024))" -gt "$((DB_BYTES * 3))" ] \
  || die "espace disque insuffisant (il faut au moins 3x la taille de la base pour dump + nouveau volume)"

echo "Relevé de référence :"
snapshot | sed 's/^/  /'

if [ "$DRY_RUN" -eq 1 ]; then
  log "Dry-run terminé : rien n'a été modifié."
  exit 0
fi

if [ "$ASSUME_YES" -ne 1 ]; then
  printf '\nL'"'"'application sera INDISPONIBLE pendant la migration. Continuer ? [oui/N] '
  read -r answer
  [ "$answer" = "oui" ] || {
    echo "Annulé."
    exit 1
  }
fi

# ---------------------------------------------------------------- 2. Dump
log "Arrêt de l'application (app, worker, beat) : plus d'écritures"
mkdir -p "$BACKUP_DIR"
cp "$COMPOSE_FILE_PATH" "$BACKUP_DIR/docker-compose.yml"
dc stop app worker beat

log "Relevé de référence + dump (pg_dump -Fc)"
snapshot > "$BACKUP_DIR/snapshot-before.txt"
dc exec -T db sh -c 'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$BACKUP_DIR/db.dump"
[ -s "$BACKUP_DIR/db.dump" ] || die "dump vide"
dc exec -T db sh -c 'exec pg_restore --list' < "$BACKUP_DIR/db.dump" > "$BACKUP_DIR/db.dump.list" \
  || die "le dump n'est pas lisible par pg_restore"
echo "Dump : $(du -h "$BACKUP_DIR/db.dump" | cut -f1), $(wc -l < "$BACKUP_DIR/db.dump.list") entrées"

# ---------------------------------------------------------------- 3. Bascule compose
log "Arrêt de la base PG17 et modification de docker-compose.yml"
dc stop db
cp "$COMPOSE_FILE_PATH" docker-compose.yml.pg17.bak
sed -i -E \
  -e 's#^([[:space:]]*image:[[:space:]]*)postgres:17-alpine#\1postgres:19-alpine#' \
  -e 's#^([[:space:]]*-[[:space:]]*)pgdata:/var/lib/postgresql/data[[:space:]]*$#\1pgdata19:/var/lib/postgresql#' \
  -e 's#^([[:space:]]+)pgdata:[[:space:]]*$#\1pgdata19:#' \
  "$COMPOSE_FILE_PATH"
grep -q 'image: postgres:19-alpine' "$COMPOSE_FILE_PATH" || die "modification de l'image échouée"
grep -Eq 'pgdata19:/var/lib/postgresql[[:space:]]*$' "$COMPOSE_FILE_PATH" || die "modification du montage échouée"
grep -Eq '^[[:space:]]+pgdata19:[[:space:]]*$' "$COMPOSE_FILE_PATH" || die "modification du volume échouée"
dc config -q || die "docker-compose.yml invalide après modification"

# ---------------------------------------------------------------- 4. PG19 + restauration
log "Démarrage de PostgreSQL 19 sur un volume neuf"
dc up -d db
# pg_isready sur le socket unix répond déjà pendant l'initialisation (serveur temporaire) :
# on attend donc le vrai serveur, joignable en TCP.
ready=0
for _ in $(seq 1 60); do
  if dc exec -T db sh -c 'pg_isready -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' > /dev/null 2>&1; then
    ready=1
    break
  fi
  sleep 2
done
[ "$ready" -eq 1 ] || die "PostgreSQL 19 ne démarre pas : docker compose logs db"
NEW_VERSION="$(dc exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c "SHOW server_version"' | tr -d '\r')"
echo "PostgreSQL $NEW_VERSION en service"

log "Restauration (pg_restore, une seule transaction)"
dc exec -T db sh -c 'exec pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --no-acl --single-transaction' < "$BACKUP_DIR/db.dump"

log "Comparaison avec le relevé de référence"
snapshot > "$BACKUP_DIR/snapshot-after.txt"
if ! diff -u "$BACKUP_DIR/snapshot-before.txt" "$BACKUP_DIR/snapshot-after.txt"; then
  die "le contenu restauré diffère de l'original (voir diff ci-dessus) : NE PAS démarrer l'application"
fi
echo "Identique : $(wc -l < "$BACKUP_DIR/snapshot-after.txt") mesures comparées"

log "Statistiques du planificateur (non transférées par dump/restore)"
dc exec -T db sh -c 'exec vacuumdb -U "$POSTGRES_USER" -d "$POSTGRES_DB" --analyze-only'

# ---------------------------------------------------------------- 5. Redémarrage
log "Redémarrage de la stack"
dc up -d --wait
dc ps

trap - ERR
cat << EOF

Migration terminée : PostgreSQL $NEW_VERSION.
  - Vérifier le site, puis 'docker compose logs --tail=50 app'.
  - docker-compose.yml a été modifié sur ce serveur : le reporter dans le dépôt (image 19-alpine,
    volume pgdata19 monté sur /var/lib/postgresql), sinon le prochain 'git pull' le remplacera.
  - Sauvegarde PG17 : $BACKUP_DIR (contient toute la base : à protéger, à supprimer plus tard).
  - Ancien volume PG17 conservé tel quel : 'docker volume ls | grep pgdata'.
    Le supprimer ('docker volume rm <projet>_pgdata') seulement après quelques jours de recul.
EOF
