#!/usr/bin/env bash
# Instala zed-db para tu usuario (sin sudo).
set -euo pipefail
cd "$(dirname "$0")"
uv python install 3.12
uv tool install --python 3.12 'harlequin[postgres,mysql]'
mkdir -p ~/.config/zed
uv tool install --python 3.12 -e . --force
for f in tasks.json keymap.json; do
  if [ -e ~/.config/zed/$f ] && ! cmp -s zed-config/$f ~/.config/zed/$f; then
    echo "Ya existe ~/.config/zed/$f: fusiónalo a mano con zed-config/$f"
  else
    cp zed-config/$f ~/.config/zed/$f
  fi
done
echo "Listo. En Zed: Ctrl+Alt+D, o 'task: spawn' -> 'zed-db: ver base de datos'."
