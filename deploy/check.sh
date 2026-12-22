#!/bin/sh
# Lancé par install.sh dans un service temporaire sans accès réseau.
set -eu
pg=$(find /usr/lib/postgresql -name initdb -type f | sort -V | tail -1)
test -x "$pg" || { echo "PostgreSQL introuvable" >&2; exit 1; }
pg=$(dirname "$pg")
work=$(mktemp -d /tmp/maxxie-tests.XXXXXXXX)
export PGDATA="$work/data"
cleanup() {
    if [ -f "$PGDATA/postmaster.pid" ]; then
        "$pg/pg_ctl" -m fast -w stop >/dev/null
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
"$pg/initdb" --no-sync --locale=C --encoding=UTF8 --auth-local=trust --auth-host=reject >/dev/null
"$pg/pg_ctl" -l "$work/server.log" -o "-h '' -k $work -F -c shared_buffers=16MB" -w start >/dev/null || {
    cat "$work/server.log" >&2
    exit 1
}
export TEST_POSTGRES_DSN="postgresql:///postgres?host=$work"
for backend in sqlite postgres; do
    echo "Tests du catalogue ($backend)"
    python3 -B -W error::ResourceWarning tests/run_postgres.py --backend "$backend" --minimum 174 || {
        if [ "$backend" = sqlite ]; then exit 41; fi
        exit 42
    }
done
