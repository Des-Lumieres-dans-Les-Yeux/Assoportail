#!/usr/bin/env bash
# migrate-helloasso-env.sh — renommage des flags HelloAsso dans un .env (P0 → P1).
#
# Contexte : le portail P1 est passé du token statique (HELLOASSO_API_TOKEN)
# à OAuth2 client_credentials (HELLOASSO_CLIENT_ID + HELLOASSO_CLIENT_SECRET,
# lus par app/config.py). Ce script migre un .env :
#   - commente l'ancienne ligne (conservée, rollback possible) ;
#   - demande les nouvelles valeurs en saisie masquée (jamais affichées,
#     jamais journalisées) ;
#   - idempotent : rien ne fait si les deux flags sont déjà définis ;
#   - mode --check : rapport booléen des 4 flags (défini/absent), zéro valeur.
#
# Usage :
#   scripts/migrate-helloasso-env.sh [--check] [chemin/.env]    (défaut : .env)
#
# Les valeurs sont saisies en interactif sur le terminal — ni ce script ni
# l'assistant qui le lance ne les voient.

set -euo pipefail

CHECK=0
if [[ "${1:-}" == "--check" ]]; then CHECK=1; shift; fi
ENV_FILE="${1:-.env}"

if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERREUR : fichier introuvable : $ENV_FILE" >&2
  exit 1
fi

# Défini = ligne non commentée `VAR=<non-vide>` ; commentée = `# ... VAR=***
is_set() { grep -qE "^[[:space:]]*${1}=[^[:space:]]" "$ENV_FILE"; }
is_defined() { grep -qE "^[[:space:]]*${1}=" "$ENV_FILE"; }
old_line_uncommented() { grep -qE "^[[:space:]]*HELLOASSO_API_TOKEN=" "$ENV_FILE"; }

# Commente une ligne `VAR=` vide (valeur absente) avant d'ajouter la bonne.
comment_out_empty() {
  local v="$1"
  if grep -qE "^[[:space:]]*${v}=[[:space:]]*$" "$ENV_FILE"; then
    sed -i "/^[[:space:]]*${v}=[[:space:]]*$/ s/^/# [valeur vide] /" "$ENV_FILE"
    echo "Ligne $v vide commentée."
  fi
}

report() {
  local v
  for v in HELLOASSO_API_TOKEN HELLOASSO_CLIENT_ID HELLOASSO_CLIENT_SECRET HELLOASSO_ORGANIZATION_SLUG; do
    if is_set "$v"; then
      echo "$v: défini (non vide)"
    elif is_defined "$v"; then
      echo "$v: présent mais VIDE"
    else
      echo "$v: absent"
    fi
  done
}

if [[ "$CHECK" -eq 1 ]]; then
  report
  exit 0
fi

if is_set HELLOASSO_CLIENT_ID && is_set HELLOASSO_CLIENT_SECRET; then
  echo "Déjà migré : HELLOASSO_CLIENT_ID et HELLOASSO_CLIENT_SECRET sont définis."
  if old_line_uncommented; then
    sed -i "/^[[:space:]]*HELLOASSO_API_TOKEN=/ s/^/# [P1] /" "$ENV_FILE"
    echo "Ligne HELLOASSO_API_TOKEN commentée."
  fi
  echo "État :"
  report
  exit 0
fi

# Saisie masquée des valeurs manquantes (jamais affichées).
CID=""
CSEC=""
if ! is_set HELLOASSO_CLIENT_ID; then
  read -rsp "Client ID HelloAsso (portail HelloAsso → API v5 → votre app) : " CID; echo
fi
if ! is_set HELLOASSO_CLIENT_SECRET; then
  read -rsp "Client secret HelloAsso : " CSEC; echo
fi
if [[ -z "$CID" || -z "$CSEC" ]]; then
  echo "ERREUR : valeur(s) vide(s) — .env NON modifié." >&2
  exit 1
fi

# Sauvegarde (permissions préservées), puis migration.
cp -p "$ENV_FILE" "$ENV_FILE.bak-pre-helloasso"

if old_line_uncommented; then
  sed -i "/^[[:space:]]*HELLOASSO_API_TOKEN=/ s/^/# [P1] /" "$ENV_FILE"
  echo "Ligne HELLOASSO_API_TOKEN commentée (conservée pour rollback)."
fi
comment_out_empty HELLOASSO_CLIENT_ID
comment_out_empty HELLOASSO_CLIENT_SECRET

{
  echo ""
  echo "# HelloAsso OAuth2 client_credentials (P1) — ajouté par migrate-helloasso-env.sh le $(date +%F)"
  [[ -n "$CID" ]] && echo "HELLOASSO_CLIENT_ID=$CID"
  [[ -n "$CSEC" ]] && echo "HELLOASSO_CLIENT_SECRET=$CSEC"
} >> "$ENV_FILE"

if ! is_set HELLOASSO_ORGANIZATION_SLUG; then
  echo "ATTENTION : HELLOASSO_ORGANIZATION_SLUG absent — requis par le service (app/config.py)." >&2
fi

echo "Migration terminée. État :"
report