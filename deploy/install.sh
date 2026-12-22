#!/bin/sh
# À exécuter sur le VPS depuis une copie de ce dépôt.
set -eu
cd "$(dirname "$0")/.."
if [ "$(id -u)" -ne 0 ]; then
    echo "Exécute ce script avec sudo." >&2
    exit 1
fi
case "${1:-}" in
    ''|--check-only) ;;
    *) echo "Usage : sudo sh deploy/install.sh [--check-only]" >&2; exit 2 ;;
esac
stage=
phase=busy
mode=${1:-}
finish() {
    rc=$?
    trap - EXIT
    if [ -n "$stage" ]; then rm -rf -- "$stage"; fi
    notifier=/usr/local/lib/maxxie-films-deploy/alerts.py
    if [ -z "$mode" ] && [ -f "$notifier" ]; then
        systemd-run --quiet --pipe --wait --collect -p EnvironmentFile=/etc/maxxie-films-bot.env \
            -p StateDirectory=maxxie-films-deploy -p StateDirectoryMode=0700 \
            /usr/bin/python3 -IB "$notifier" "$phase" || echo "Alerte non confirmée." >&2
    fi
    exit "$rc"
}
trap finish EXIT
exec 9>/run/maxxie-films-deploy.lock
flock -n 9 || { echo "Déploiement déjà en cours." >&2; exit 1; }

phase=prepare
# Préparer les dépendances uniquement lors de la première installation.
if [ ! -d /opt/maxxie-films-bot ] && [ -z "${1:-}" ]; then
    apt-get install -y postgresql python3-psycopg python3-telethon python3-pil
fi
app='thumbnails.py catalogue_features.py catalogue_ui.py enrich_catalogue.py monitor.py reconcile_catalogue.py database.py migrate_postgres.py bot.py catalogue.py search.py telegram_api.py openai_api.py posters.py backups.py deploy/setup_postgres.py deploy/configure.py deploy/configure_openai.py deploy/configure_posters.py'
units='deploy/maxxie-films-thumbnails.service deploy/maxxie-films-thumbnails.timer deploy/maxxie-films-bot.service deploy/maxxie-films-backup.service deploy/maxxie-films-backup.timer deploy/maxxie-films-monitor.service deploy/maxxie-films-monitor.timer deploy/maxxie-films-reconcile.service deploy/maxxie-films-reconcile.timer'
stage=$(mktemp -d /run/maxxie-release.XXXXXXXX)
# La copie testée appartient à root et reste en lecture seule pour les tests.
for file in $app $units deploy/check.sh tests/run_postgres.py tests/test_*.py; do
    install -D -m 644 "$file" "$stage/$file"
done
chmod 755 "$stage" "$stage/tests" "$stage/deploy"
cd "$stage"
phase=tests
if ! systemd-run --quiet --wait --pipe --collect --working-directory="$stage"     -p User=nobody -p InaccessiblePaths=-/run/postgresql -p PrivateTmp=yes -p PrivateNetwork=yes -p ProtectHome=yes     -p ProtectSystem=strict -p NoNewPrivileges=yes -p Nice=15 -p RuntimeMaxSec=10min     /usr/bin/env -i PATH=/usr/bin:/bin LANG=C.UTF-8 HOME=/tmp /bin/sh deploy/check.sh; then
    echo "Déploiement bloqué : contrôle des tests non validé." >&2
    exit 1
fi
echo "Contrôle SQLite et PostgreSQL réussi."
if [ "${1:-}" = --check-only ]; then exit 0; fi

phase=install
if ! id maxxie-films-bot >/dev/null 2>&1; then
    useradd --system --user-group --no-create-home --shell /usr/sbin/nologin maxxie-films-bot
fi
install -d -m 755 /opt/maxxie-films-bot
install -m 644 $app /opt/maxxie-films-bot/
install -d -m 700 /var/backups/maxxie-films-bot
install -m 644 $units /etc/systemd/system/
systemctl enable --now postgresql
python3 /opt/maxxie-films-bot/setup_postgres.py
systemctl daemon-reload
systemctl enable --now maxxie-films-backup.timer maxxie-films-monitor.timer maxxie-films-reconcile.timer
echo 'Fichiers installés. Le service n’a pas été démarré.'
echo 'Configurer : sudo python3 /opt/maxxie-films-bot/configure.py'
phase=done
