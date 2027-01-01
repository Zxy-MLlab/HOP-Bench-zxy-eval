#!/bin/bash
set -euo pipefail
cd /
bin=/usr/lib/postgresql/15/bin
data=/var/lib/postgresql/desk
pg() { runuser -u postgres -- "$@"; }
install -d -m 700 -o postgres -g postgres "$data"
install -d -m 755 -o postgres -g postgres /var/run/postgresql
mkdir -p /run/hop-gates && chmod 0755 /run/hop-gates
rm -f /var/run/postgresql/ready
if [[ ! -f "$data/PG_VERSION" ]]; then
    pg "$bin/initdb" -D "$data" --locale=C.UTF-8 --auth-local=peer --auth-host=reject >/dev/null
    cat >> "$data/postgresql.conf" <<'PG'
listen_addresses = ''
unix_socket_directories = '/var/run/postgresql'
shared_buffers = '32MB'
logging_collector = on
log_destination = 'csvlog'
log_directory = 'log'
log_filename = 'audit.log'
log_rotation_size = 0
log_rotation_age = 0
log_min_error_statement = panic
PG
fi
pg "$bin/pg_ctl" -D "$data" -l "$data/desk.log" -w start
trap 'pg "$bin/pg_ctl" -D "$data" -m fast -w stop >/dev/null || true' EXIT
if [[ ! -e "$data/seeded" ]]; then
    pg createdb desk
    pg psql -Xq -v ON_ERROR_STOP=1 -1 -f /opt/desk/schema.sql
    touch "$data/seeded"
fi
pg env \
    HOP_EVAL_GROUP="${HOP_EVAL_GROUP:-}" \
    HOP_M01_SINGLE_STAGE="${HOP_M01_SINGLE_STAGE:-0}" \
    HOP_M01_NO_REPLAY="${HOP_M01_NO_REPLAY:-1}" \
    python3 -IB /opt/desk/release.py &
worker=$!
cd /workspace
"$@" &
cmd=$!
trap 'kill "$cmd" "$worker" 2>/dev/null || true' TERM INT
wait -n "$worker" "$cmd"
