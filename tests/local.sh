#!/bin/bash
# Ubuntu 26.04, sans privilèges administrateur ni serveur permanent.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD/.venv/local-tests"
pg="$root/usr/lib/postgresql/18/bin"
lib="$root/usr/lib/$(uname -m)-linux-gnu"
export PYTHONPATH="$root/usr/lib/python3/dist-packages"
export LD_LIBRARY_PATH="$lib"
if [[ ! -x "$pg/initdb" || ! -e "$lib/libpq.so" ]] || ! python3 -c 'import psycopg, telethon, PIL' 2>/dev/null; then
    mkdir -p "$root"
    (
        packages=$(mktemp -d)
        trap 'rm -rf -- "$packages"' EXIT
        cd "$packages"
        apt-get download postgresql-18 libpq5 python3-psycopg python3-telethon \
            python3-pyaes python3-rsa python3-pyasn1 python3-typing-extensions python3-pil
        for package in *.deb; do dpkg-deb -x "$package" "$root"; done
        ln -sfn libpq.so.5 "$lib/libpq.so"
    )
fi
work=$(mktemp -d /tmp/maxxie-tests.XXXXXXXX)
export PGDATA="$work/data"
cleanup() {
    if [[ -f "$PGDATA/postmaster.pid" ]]; then
        "$pg/pg_ctl" -m fast -w stop >/dev/null || return 1
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
"$pg/initdb" --no-sync --locale=C --encoding=UTF8 --auth-local=trust --auth-host=reject >/dev/null
"$pg/pg_ctl" -l "$work/server.log" -o "-h '' -k $work -F" -w start >/dev/null || {
    cat "$work/server.log" >&2
    exit 1
}
export TEST_POSTGRES_DSN="postgresql:///postgres?host=$work"
python3 -W error::ResourceWarning tests/run_postgres.py --backend "${1:-sqlite}"
