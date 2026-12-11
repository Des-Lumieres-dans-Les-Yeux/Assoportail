#!/bin/sh
# Tests Assoportail (MD-6) : DSN de test local (fichier 600 hors repo,
# machine de dev — absent des autres machines, la mesure échoue alors
# bruyamment) + venv du checkout principal. Exécuté par verify_clean
# dans un worktree propre : le code vient du worktree, les dépendances
# du venv du checkout principal.
envfile="$HOME/.hermes/cache/scratch/asso-conv-verify-env"
if [ -f "$envfile" ]; then
  set -a
  . "$envfile"
  set +a
fi
common_dir=$(git rev-parse --git-common-dir 2>/dev/null) || common_dir=""
if [ -n "$common_dir" ]; then
  main_dir=$(dirname "$common_dir")
else
  main_dir="$PWD"
fi
if [ -x "$main_dir/.testenv/bin/python" ]; then
  exec "$main_dir/.testenv/bin/python" -m pytest -q tests "$@"
fi
exec python3 -m pytest -q tests "$@"
