#!/usr/bin/env bash
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Purpose: the repo's one test Postgres (compose file .devkit/compose.testdb.yaml, project <project>-testdb), shared by every
#          checkout. A checkout's databases all start with its prefix <db_base>_<ns>: ns is the first 8 hex of shasum of the
#          checkout's top path (as e2e.sh and wt-env.sh); db_base is KIT_WT_DB_BASE, else the project with dashes as underscores.
#          Never started by `make check`: a unit that needs a database is slow and runs in check-full.
# Usage:   testdb.sh up               start the server if it is not healthy (idempotent); first `docker-reclaim.sh --dead-runs`;
#                                     a stopped one is recreated (--force-recreate: the data is a tmpfs, FB-1377)
#          testdb.sh down             take the compose project down (only <project>-testdb, by its project label)
#          testdb.sh status           up or down, and the port
#          testdb.sh probe            read-only, for preflight's testdb.up row: the container healthy, its compose network present,
#                                     TCP on 127.0.0.1:TESTDB_PORT; exit 1 with the cause as the last line (no write, no reclaim);
#                                     no TESTDB_PORT is a repo that does not use this server: exit 0, no docker call (DK-173)
#          testdb.sh reap-idle [--dry-run]  stop (`compose stop`, never rm or kill; the data is a tmpfs and `up` recreates it) the
#                                     server when no client has connected for KIT_DEV_IDLE_H hours (whole hours, default 2), judged as
#                                     dev-proc.sh reap-idle judges a dev server: the last tick that saw a client is recorded in
#                                     <main>/.artifacts/testdb/<project>-testdb.peer (one record for every checkout, since they share
#                                     the server); a client is an ESTABLISHED connection on TESTDB_PORT (`lsof -nP -iTCP:<port>
#                                     -sTCP:ESTABLISHED`) or a client backend in pg_stat_activity; CPU is no signal. A server that is
#                                     not running, a recreated one (another container id) or an unreadable count is never stopped.
#                                     No TESTDB_PORT: no-op. Run by wt-reap.sh in the tick that runs dev-proc.sh reap-idle.
#                                     KIT_DEV_NOW (epoch seconds; unset or not an integer: now) is its clock.
#          testdb.sh clone <template> this checkout's database <prefix> made from <template> (dropped first, WITH FORCE), STRATEGY
#                                     FILE_COPY; prints DATABASE_URL=. The template is the caller's (go/testdb names its own)
#          testdb.sh sweep            drop every <db_base>_<ns>[_...] and t_<ns>_<hash> (the go-foundation unit's, FB-1272) database whose
#                                     ns names no live checkout of this repo (`git worktree list`, a missing path is gone; the main
#                                     checkout and this one are live); its last line is the summed size of every database left
# Values:  TESTDB_PORT (config/ports.env, the opt-in: up and clone need it; never in KIT_WT_PORT_VARS), TESTDB_IMAGE (pin override),
#          KIT_PROJECT (environment, else .devkit/config.env), KIT_DOCKER_TIMEOUT (seconds per docker call, default 15).
# Safety:  a drop names a database that matches ^<db_base>_<8 hex> or ^t_<8 hex>_ and nothing else: not `postgres`, not a template
#          (tmpl_*, tpl_*), not another project's. The container is reached by its name <project>-testdb only.
# Exit:    0 ok, 1 a docker or database failure, 2 a missing value, 64 usage.
set -uo pipefail
root="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$root" || exit 2
die() { echo "testdb: $*" >&2; exit 1; }
verb="${1:-}"
dry=0
case "$verb" in
  up | down | status | sweep | probe) [ "$#" -eq 1 ] || verb="" ;;
  clone) [ "$#" -eq 2 ] || verb="" ;;
  reap-idle) if [ "$#" -eq 2 ] && [ "$2" = "--dry-run" ]; then dry=1; elif [ "$#" -ne 1 ]; then verb=""; fi ;;
  *) verb="" ;;
esac
[ -n "$verb" ] || { echo "usage: testdb.sh up | down | status | probe | sweep | reap-idle [--dry-run] | clone <template>" >&2; exit 64; }

if [ -z "${KIT_PROJECT:-}" ] && [ -f .devkit/config.env ]; then
  KIT_PROJECT="$(sed -n 's/^KIT_PROJECT=//p' .devkit/config.env | sed -n 1p | tr -d "\"'")"
fi
proj="${KIT_PROJECT:-}"
printf '%s' "$proj" | grep -E '^[a-z][a-z0-9-]*$' >/dev/null || { echo "testdb: KIT_PROJECT is not a project slug (environment or .devkit/config.env)" >&2; exit 2; }
# shellcheck source=/dev/null
if [ -f config/ports.env ]; then set -a; . config/ports.env; set +a; fi
base="${KIT_WT_DB_BASE:-${proj//-/_}}"
printf '%s' "$base" | grep -E '^[a-z][a-z0-9_]*$' >/dev/null || { echo "testdb: KIT_WT_DB_BASE must be [a-z][a-z0-9_]* (got '$base')" >&2; exit 2; }
ctr="$proj-testdb"
compose=(docker compose -p "$ctr" -f .devkit/compose.testdb.yaml --project-directory .)
ns_of() { printf %s "$1" | shasum | cut -c1-8; }
top="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
prefix="${base}_$(ns_of "$top")"

need_port() {
  [ -n "${TESTDB_PORT:-}" ] || { echo "testdb: TESTDB_PORT is not set" >&2; echo "next: add TESTDB_PORT to config/ports.env" >&2; exit 2; }
  case " ${KIT_WT_PORT_VARS:-} " in
    *" TESTDB_PORT "*) echo "testdb: TESTDB_PORT is in KIT_WT_PORT_VARS: a worktree would get its own port and a second server" >&2
      echo "next: remove TESTDB_PORT from KIT_WT_PORT_VARS in config/ports.env" >&2; exit 2 ;;
  esac
}
# Hard timeout per call (perl alarm survives exec): a wedged Docker must not hang us.
dk() { perl -e 'alarm shift; exec @ARGV or die "exec: $!\n"' "${KIT_DOCKER_TIMEOUT:-15}" docker "$@"; }
sql() { dk exec "$ctr" psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres -Atc "$1"; }
healthy() { [ -n "$(dk ps -q --filter "name=^$ctr\$" --filter health=healthy 2>/dev/null)" ]; }

case "$verb" in
  up)
    need_port
    # Before anything is created: take away what a killed run left. This server has no run label, so it is never one of them.
    if [ -f scripts/kit/docker-reclaim.sh ]; then bash scripts/kit/docker-reclaim.sh --dead-runs || echo "testdb: dead-run reclaim failed; going on" >&2; fi
    if healthy; then echo "testdb: $ctr is up on 127.0.0.1:$TESTDB_PORT"; exit 0; fi
    img="$("${compose[@]}" config --images 2>/dev/null | sed -n 1p)"; dk image inspect "$img" >/dev/null 2>&1 || "${compose[@]}" pull -q postgres || die "cannot pull image $img" # FB-1207: the tmpfs is where the image declares its VOLUME (Postgres 18+: the parent), read not parsed from a tag
    unset TESTDB_PG_MOUNT; case "$(dk image inspect --format '{{json .Config.Volumes}}' "$img" 2>/dev/null)" in *'"/var/lib/postgresql":'*) export TESTDB_PG_MOUNT=/var/lib/postgresql ;; esac
    # FB-1377: a stopped server (a Docker restart leaves it Exited) is recreated, not started: its network may have been removed
    # since, and `compose up` would start the old container on the old network id ("network <id> not found") while it only
    # recreates the network by name. Nothing is lost: the data is a tmpfs, gone with the stop, and no volume carries it. A server
    # that is running or starting (a sibling checkout's `up` in flight) is left alone: recreate only what is stopped.
    stopped="$(dk ps -a -q --filter "name=^$ctr\$" --filter status=exited --filter status=created --filter status=dead 2>/dev/null)"
    recreate=(); [ -z "$stopped" ] || recreate=(--force-recreate)
    "${compose[@]}" up -d --wait ${recreate[@]+"${recreate[@]}"} || die "$ctr did not come up (docker compose, see above)"
    echo "testdb: $ctr is up on 127.0.0.1:$TESTDB_PORT" ;;
  down)
    TESTDB_PORT="${TESTDB_PORT:-0}" "${compose[@]}" down || die "compose down failed for $ctr" ;;
  probe)
    # Read calls only (ps, network inspect, a TCP connect): the repair is `up`, preflight's to run (fix = safe). The connect is
    # blocking under an alarm: IO::Socket's own Timeout takes a refused connect for an open port on macOS (measured).
    # DK-173, REQ-5: the server is opt-in (one TESTDB_PORT line, kit-testdb.mk). A repo without it does not use it (it may run
    # its own test Postgres): green with no docker call, so the row neither refuses it nor starts a server it never asked for.
    [ -n "${TESTDB_PORT:-}" ] || { echo "testdb: not used here (no TESTDB_PORT in config/ports.env): nothing to probe"; exit 0; }
    healthy || { echo "testdb: $ctr is not running healthy" >&2; exit 1; }
    dk network inspect "${ctr}_default" >/dev/null 2>&1 || { echo "testdb: network ${ctr}_default is gone" >&2; exit 1; }
    perl -MIO::Socket::INET -e 'alarm 2; IO::Socket::INET->new(PeerAddr => "127.0.0.1", PeerPort => $ARGV[0], Proto => "tcp") or exit 1' "$TESTDB_PORT" \
      || { echo "testdb: nothing answers on 127.0.0.1:$TESTDB_PORT" >&2; exit 1; }
    echo "testdb: $ctr is up on 127.0.0.1:$TESTDB_PORT" ;;
  status)
    if healthy; then echo "testdb: $ctr is up on 127.0.0.1:${TESTDB_PORT:-?}"; else echo "testdb: $ctr is down"; fi ;;
  reap-idle)
    # A repo without TESTDB_PORT does not use this server (DK-173): nothing to judge, no docker call. TESTDB_PORT is only the
    # lsof key here (no need_port: a mis-set port must not keep an idle server up, the pg_stat_activity count does not use it).
    [ -n "${TESTDB_PORT:-}" ] || { echo "testdb: not used here (no TESTDB_PORT in config/ports.env): nothing to reap"; exit 0; }
    limit="${KIT_DEV_IDLE_H:-2}"
    case "$limit" in '' | *[!0-9]*) die "KIT_DEV_IDLE_H must be whole hours, got '$limit'" ;; esac
    now="${KIT_DEV_NOW:-}"
    case "$now" in '' | *[!0-9]*) now="$(date +%s)" ;; esac
    # Only the repo's own server: its container name, exactly, and it is stopped through its compose project below.
    cid="$(dk ps -q --filter "name=^$ctr\$" 2>/dev/null | sed -n 1p)"
    [ -n "$cid" ] || { echo "testdb: $ctr is not running; nothing to reap"; exit 0; }
    # A client: a connection on the port as the host sees it, or a client backend as the server sees it (a published port that
    # does not pass the host, as under Linux NAT, is seen only by the second). "None" needs the server's own count.
    peer=0
    if command -v lsof >/dev/null 2>&1 && [ -n "$(lsof -nP -iTCP:"$TESTDB_PORT" -sTCP:ESTABLISHED 2>/dev/null)" ]; then peer=1; fi
    if [ "$peer" -eq 0 ]; then
      n="$(sql "SELECT count(*) FROM pg_stat_activity WHERE backend_type = 'client backend' AND pid <> pg_backend_pid()" 2>/dev/null)" || n=""
      case "$n" in '' | *[!0-9]*) echo "testdb: $ctr: its connections cannot be read; kept"; exit 0 ;; esac
      [ "$n" -eq 0 ] || peer=1
    fi
    # One record for every checkout (they share the server): <main>/.artifacts/testdb/<ctr>.peer = "<container id> <epoch>".
    common="$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null)" || common=""
    main="$root"; [ -z "$common" ] || main="$(dirname "$common")"
    rec="$main/.artifacts/testdb/$ctr.peer"
    at=""; rcid=""
    if [ -f "$rec" ]; then read -r rcid at <"$rec" || true; fi
    case "$at" in '' | *[!0-9]*) at="" ;; esac
    if [ "$peer" -eq 1 ] || [ -z "$at" ] || [ "$rcid" != "$cid" ] || [ "$now" -lt "$at" ]; then
      if [ "$dry" -eq 0 ]; then
        mkdir -p "$main/.artifacts/testdb" || die "cannot create $main/.artifacts/testdb"
        [ -f "$main/.artifacts/.gitignore" ] || printf '*\n' >"$main/.artifacts/.gitignore"   # .artifacts/ ignores itself
        if ! { printf '%s %s\n' "$cid" "$now" >"$rec.tmp.$$" && mv "$rec.tmp.$$" "$rec"; }; then rm -f "$rec.tmp.$$"; die "cannot write $rec"; fi
      fi
      if [ "$peer" -eq 1 ]; then echo "testdb: $ctr: a client is connected; kept"; else echo "testdb: $ctr: first read, no client yet; kept"; fi
      exit 0
    fi
    idle=$((now - at))
    if [ "$idle" -lt $((limit * 3600)) ]; then echo "testdb: $ctr: no client for $((idle / 60)) min (limit $limit h); kept"; exit 0; fi
    echo "testdb: $ctr: no client for $((idle / 3600)) h, over the $limit h idle limit"
    if [ "$dry" -eq 1 ]; then echo "testdb: $ctr: would stop it (compose stop)"; exit 0; fi
    "${compose[@]}" stop >/dev/null || die "compose stop failed for $ctr"
    rm -f "$rec"
    echo "testdb: $ctr: stopped (the next testdb.sh up recreates it)" ;;
  clone)
    need_port
    tpl="$2"
    printf '%s' "$tpl" | grep -E '^[a-z][a-z0-9_]*$' >/dev/null || die "template name '$tpl' must be [a-z][a-z0-9_]*"
    printf '%s' "$tpl" | grep -E "^${base}_[0-9a-f]{8}" >/dev/null && die "template '$tpl' is a checkout database, not a template"
    healthy || die "$ctr is not running"
    sql "DROP DATABASE IF EXISTS \"$prefix\" WITH (FORCE)" >/dev/null || die "cannot drop $prefix"
    sql "CREATE DATABASE \"$prefix\" TEMPLATE \"$tpl\" STRATEGY FILE_COPY" >/dev/null || die "cannot create $prefix from $tpl"
    echo "DATABASE_URL=postgres://postgres@127.0.0.1:$TESTDB_PORT/$prefix" ;;
  sweep)
    healthy || { echo "testdb: sweep: $ctr is not running; nothing to do"; exit 0; }
    live=" $(ns_of "$top")"
    while IFS= read -r line; do
      case "$line" in "worktree "*) [ -d "${line#worktree }" ] && live="$live $(ns_of "${line#worktree }")" ;; esac
    done < <(git worktree list --porcelain 2>/dev/null)
    # FB-1272: two name shapes are ours. <base>_<ns>[_...] is a checkout's own; t_<ns>_<hash> is the go-foundation unit's per-test
    # database (its ns is this same 8 hex). tmpl_*, tpl_* and every other name are never listed: a unit's templates are per package
    # and digest, with no ns to judge, and the tmpfs server keeps them small.
    own="^${base}_[0-9a-f]{8}(_|\$)"; unit='^t_[0-9a-f]{8}_'
    dbs="$(sql "SELECT datname FROM pg_database WHERE datname ~ '($own|$unit)' ORDER BY 1")" || die "cannot list databases"
    gone=0; kept=0
    for db in $dbs; do
      if printf '%s' "$db" | grep -E "$own" >/dev/null; then n="${db:$((${#base} + 1)):8}"
      elif printf '%s' "$db" | grep -E "$unit" >/dev/null; then n="${db:2:8}"
      else continue; fi
      case "$live " in
        *" $n "*) kept=$((kept + 1)) ;;
        *) sql "DROP DATABASE \"$db\" WITH (FORCE)" >/dev/null || die "cannot drop $db"; gone=$((gone + 1)) ;;
      esac
    done
    echo "testdb: sweep: dropped $gone databases of gone checkouts, kept $kept of live ones"
    # The last line: what the server holds now, every database summed (the data is a tmpfs, so this is memory). A size that
    # cannot be read is said, never a failure of the sweep.
    left="$(sql "SELECT coalesce(sum(pg_database_size(datname)), 0)::bigint FROM pg_database" 2>/dev/null)" || left=""
    case "$left" in '' | *[!0-9]*) echo "testdb: sweep: the size of the databases left is unreadable" ;;
      *) echo "testdb: sweep: databases left use $((left / 1048576)) MB ($left bytes)" ;; esac ;;
esac
