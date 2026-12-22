#!/bin/sh
# À exécuter manuellement sur un VPS déjà configuré, depuis une version relue.
set -eu
cd "$(dirname "$0")/.."
dest=/usr/local/lib/maxxie-films-deploy
install -d -m755 "$dest"
install -m644 deploy/alerts.py telegram_api.py deploy/auto_deploy.py deploy/check.sh tests/run_postgres.py .github/workflows/tests.yml "$dest/"
install -m644 deploy/maxxie-films-deploy.service deploy/maxxie-films-deploy.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now maxxie-films-deploy.timer
systemd-run --quiet --pipe --wait --collect -p EnvironmentFile=/etc/maxxie-films-bot.env \
    -p StateDirectory=maxxie-films-deploy -p StateDirectoryMode=0700 \
    /usr/bin/python3 -IB "$dest/alerts.py" controller || echo "Alerte non confirmée." >&2
