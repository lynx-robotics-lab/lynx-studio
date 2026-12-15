#!/usr/bin/env bash
# Push this checkout's Python app (and with --rigd this machine's release rigd) to a machine that has the deb installed,
# as a dev copy that runs on top of it: no build, no sudo, the installed app untouched.
# Usage: packaging/dev-push.sh USER@HOST [--rigd]
#   on HOST: `lynx-studio-dev` (or "Lynx Studio (dev)" in the app menu) runs the pushed code with the installed
#   venv; its output goes to ~/.local/share/lynx-studio-dev/app.log. Remove the dev copy: `lynx-studio-dev --remove`.
# The dev copy's version reads <version>+dev.<commit>[.dirty], shown in the footer, so it is never mistaken for a release.
set -euo pipefail
HOST="${1:?usage: $0 USER@HOST [--rigd]}"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
D='.local/share/lynx-studio-dev'
SSHOPT="${SSHOPT:-}"  # extra ssh options, e.g. SSHOPT="-i ~/.ssh/key -o IdentitiesOnly=yes"
TAG="$(git rev-parse --short HEAD)$(git diff --quiet HEAD -- app core || echo .dirty)"

ssh $SSHOPT "$HOST" "mkdir -p $D/bin"
rsync -e "ssh $SSHOPT" -a --delete --exclude __pycache__ --exclude node_modules app/lynx_studio/ "$HOST:$D/lynx_studio/"
ssh $SSHOPT "$HOST" "sed -i 's/^__version__ = \"\\([^\"+]*\\).*\"/__version__ = \"\\1+dev.$TAG\"/' $D/lynx_studio/__init__.py"
if [ "${2:-}" = --rigd ]; then
  (cd core && cargo build --release -q -p rigd)
  rsync -e "ssh $SSHOPT" -a core/target/release/rigd "$HOST:$D/bin/"
fi

ssh $SSHOPT "$HOST" "mkdir -p .local/bin .local/share/applications && cat > .local/bin/lynx-studio-dev && chmod +x .local/bin/lynx-studio-dev" <<'SH'
#!/bin/sh
# Lynx Studio dev copy (packaging/dev-push.sh): the pushed Python package (and rigd, if pushed) over the installed deb.
D="$HOME/.local/share/lynx-studio-dev"
if [ "${1:-}" = --remove ]; then
  rm -rf "$D" "$HOME/.local/share/applications/lynx-studio-dev.desktop" "$0"; echo "dev copy removed"; exit 0
fi
# the dev package first, then the installed venv's (rigpy, ...): rigd hands this path to lynx-zed, which runs on the
# system python and needs rigpy to record
for sp in /opt/lynx-studio/venv/lib/python3*/site-packages; do VENV_SP="${VENV_SP:+$VENV_SP:}$sp"; done
export PYTHONPATH="$D${VENV_SP:+:$VENV_SP}${PYTHONPATH:+:$PYTHONPATH}"
[ -x "$D/bin/rigd" ] && export LYNX_RIGD="$D/bin/rigd"
echo "=== $(date -Is) $(grep __version__ "$D/lynx_studio/__init__.py")" >> "$D/app.log"
exec /usr/bin/lynx-studio "$@" >> "$D/app.log" 2>&1
SH
ssh $SSHOPT "$HOST" "sed -e 's/^Name=.*/Name=Lynx Studio (dev)/' -e \"s|^Exec=.*|Exec=\$HOME/.local/bin/lynx-studio-dev|\" \
  /usr/share/applications/lynx-studio.desktop > .local/share/applications/lynx-studio-dev.desktop"
echo "pushed $TAG to $HOST: run lynx-studio-dev there (restart it if it was running)"
