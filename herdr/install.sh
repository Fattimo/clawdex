#!/bin/sh
# Link the Clawdex Herdr mods, layout and helpers into a Herdr app home.
#   ./herdr/install.sh            # links into ~/.config/herdr-app
#   HERDR_APP_HOME=/path ./herdr/install.sh
# Existing files are left alone; pass --force to replace them with links
# (the replaced file is kept as <name>.before-clawdex).
set -eu

here="$(cd "$(dirname "$0")" && pwd)"
home="${HERDR_APP_HOME:-$HOME/.config/herdr-app}"
force=0
[ "${1:-}" = "--force" ] && force=1

link() {
  src="$1" dst="$2"
  mkdir -p "$(dirname "$dst")"
  if [ -L "$dst" ] && [ "$(readlink "$dst")" = "$src" ]; then
    echo "ok       $dst"; return
  fi
  if [ -e "$dst" ] || [ -L "$dst" ]; then
    if [ "$force" -ne 1 ]; then echo "skip     $dst (exists; use --force)"; return; fi
    mv "$dst" "$dst.before-clawdex"
  fi
  ln -s "$src" "$dst"
  echo "linked   $dst"
}

# A mod folder without mod.json docks into the shown layout at once, so every
# mod here ships its mod.json; link whole folders.
for mod in "$here"/mods/*/; do
  name="$(basename "$mod")"
  link "${mod%/}" "$home/mods/$name"
done
link "$here/layouts/three-columns.json" "$home/layouts/three-columns.json"
link "$here/bin/session-preamble" "$home/bin/session-preamble"

cat <<EOF

Next:
  1. Set the orchestrator terminal address in layouts/three-columns.json
     (the two "terminal" blocks in the left column; default "t99").
  2. Set the repo the PR list watches ("repo": "owner/repo").
  3. Optional: write $home/AGENTS.local.md with your own rules; the
     SessionStart preamble prints the part that fits each terminal's role.
  4. Choose the three-columns layout in Herdr.
EOF
