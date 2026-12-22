#!/bin/sh
# À exécuter manuellement sur un VPS déjà configuré, depuis une version relue.
set -eu
cd "$(dirname "$0")/.."
dest=/usr/local/lib/maxxie-films-deploy
install -d -m755 "$dest"
install -m644 deploy/auto_deploy.py deploy/check.sh tests/run_postgres.py .github/workflows/tests.yml "$dest/"
install -m644 deploy/maxxie-films-deploy.service deploy/maxxie-films-deploy.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now maxxie-films-deploy.timer
