#!/usr/bin/env bash
# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Purpose: remove docker leftovers of THIS project only (label dev.<project>.owner=<project>); never anything else.
#          <project> is KIT_PROJECT (env, else .devkit/config.env).
# Usage:   scripts/kit/docker-reclaim.sh [--dry-run] [--auto] [--deep] [--stop]
#          scripts/kit/docker-reclaim.sh --dead-runs      (alone: a kit stack script calls it before it creates anything)
#   --dead-runs  what a killed run left (FB-1147): among the containers and networks carrying the owner label, those whose
#            dev.<p>.run label names a process that is no longer alive (ps -p), and the networks with no run label and no
#            container (the old template's leftovers). Containers go first (`docker rm -f`: a SIGKILLed client leaves its
#            container running, so the network keeps an endpoint), then the networks that are empty by then. Kept: an object
#            of a live run (a sibling worktree that created its network and not yet its container), a run label that is not a
#            number, a network with a container left, another owner's, an unlabelled one, and a container with a lifecycle
#            label whose stack is not test or e2e; and (FB-1377) a network any container still references, exited or not: `docker
#            network inspect` counts only running endpoints, so an exited kept container (the testdb server after a Docker
#            restart) would keep a dangling network id and its next start fail. No prune, no builder step, no stamp.
#   --stop   (devkit stop) first `docker stop` the RUNNING containers carrying the owner label, then the removals below run
#            on the labelled lists again (the stopped ones now go); dev volumes stay (no --deep: refused together), the
#            builder prune below is skipped (it is unscoped, R-129); with --dry-run nothing is stopped, the line says would.
#   removes: NON-running stack=e2e containers (another worktree's e2e may be running) and the e2e volumes /
#            networks nothing uses; stopped containers; unused stack=test volumes; unused networks (unused = no container
#            of any status references it, FB-1377: a kept exited container keeps its network).
#   keeps, in EVERY mode (default, --dry-run, --auto, --deep, --stop):
#            a volume labelled dev.<p>.class=data (no way back but a copy: not even --deep removes it), and a stopped
#            container carrying dev.<p>.lifecycle (any value) whose dev.<p>.stack is not test or e2e: an idle-stopped dev
#            container keeps its layer for the repo's `up` target. A stopped container goes only when its stack is test or
#            e2e, or it has no lifecycle label (labels: standards/docker.md). --stop still stops a running lifecycle
#            container, but does not then remove it.
#            Images: an image carrying all of dev.<p>.owner=<p>, dev.<p>.stack=test and dev.<p>.ns=<8 hex> whose checkout is
#            gone (no `git worktree list` path of this checkout hashes to the ns); `docker image rm <id>`, never a prune.
#            Also every DANGLING image (no tag) carrying dev.<p>.owner=<p> (FB-504), whatever its other labels; the same
#            `docker image rm <id>`, never a prune; the dry run counts them.
#            Kept: an image any container references; the gone-checkout step is skipped (one line) when the worktree list
#            cannot be read.
#            Aged images: an image carrying dev.<p>.owner=<p> (any stack, any other label) created more than
#            ${KIT_IMAGE_UNUSED:-168h} ago (the daemon's `until` filter; the value looks like 168h / 90m / 2h30m), that no
#            container of any status references, and that is not the newest image of a repository it is tagged in (a family is
#            the repository; its tags are the per-commit or per-ns variants): the newest of a family stays, so the next run does
#            not rebuild from nothing. Removed by its repository:tag references, never by id (an image with two tags refuses an
#            id without force) and never a prune; one line per image says what went (the dry run says would). An image the
#            daemon refuses as having dependent child images is kept with one note, never a failure. Pulled base images and
#            other owners' images carry no owner label of this project and are never listed.
#   --deep   also running stack=e2e containers (+ all e2e volumes/networks) and unused stack=dev volumes
#            (named dev volumes) that are not class=data.
#   --auto   at most once per 24h (stamp .artifacts/stamps/docker-reclaim); silent skip when docker is down.
#   --dry-run  only report what would go.
#   Build cache (standards/docker.md) — the ONE unscoped step, because BuildKit cache records carry no labels:
#            `docker builder prune --all --force --filter until=${KIT_BUILDCACHE_UNUSED:-72h}` on the default builder only
#            (run with BUILDX_BUILDER unset so an env override can't pick a foreign builder; --all = unused
#            records, not only dangling ones, the sanctioned exception; no --builder, no system/image/volume prune),
#            at most once per 24h via its own stamp
#            .artifacts/stamps/docker-builder-prune (manual and --auto alike), never under --dry-run (the command is
#            printed instead). `until` semantics, docs.docker.com/reference/cli/docker/buildx/prune ("--filter until:
#            keep records that have been used in the last <duration>"): it is LAST-USED age, not creation age, so
#            only records idle for more than the duration go. The value must look like 72h / 90m / 2h30m.
#   A volume docker refuses as "in use" (another lane's run holds it, FB-954) is skipped with one warning line naming it;
#            it never fails the run. Any other removal failure does.
#   A container or image another reclaim removed first (FB-1357: the daemon says No such container / No such image /
#            unrecognized image ID / not found) is gone, the goal state: no failure, and not counted as removed by this run.
# Exit:    0 ok, 1 a removal failed / docker unreachable, 64 usage.
set -uo pipefail

root="$(cd "$(dirname "$0")/../.." && pwd)"
if [ -z "${KIT_PROJECT:-}" ] && [ -f "$root/.devkit/config.env" ]; then
  KIT_PROJECT="$(sed -n 's/^KIT_PROJECT=//p' "$root/.devkit/config.env" | sed -n 1p | tr -d "\"'")"
fi
proj="${KIT_PROJECT:-}"
if ! printf '%s' "$proj" | grep -E '^[a-z][a-z0-9-]*$' >/dev/null; then
  echo "docker-reclaim: KIT_PROJECT is not set to a project slug (env or .devkit/config.env); refusing to guess a label" >&2; exit 64
fi
stamp="$root/.artifacts/stamps/docker-reclaim"
owner="label=dev.$proj.owner=$proj"
stack_label="label=dev.$proj.stack"
lifecycle_label="label=dev.$proj.lifecycle"
class_data="label=dev.$proj.class=data"
bc_stamp="$root/.artifacts/stamps/docker-builder-prune"
bc_unused="${KIT_BUILDCACHE_UNUSED:-72h}"

# stamp_touch <file>: create it; .artifacts/ ignores itself, so a repo needs no .gitignore edit for it
stamp_touch() {
  mkdir -p "$(dirname "$1")" && : >"$1"
  [ -f "$root/.artifacts/.gitignore" ] || printf '*\n' >"$root/.artifacts/.gitignore"
}

dry=0; auto=0; deep=0; stop=0; dead=0
for a in "$@"; do
  case "$a" in
    --dry-run) dry=1 ;; --auto) auto=1 ;; --deep) deep=1 ;; --stop) stop=1 ;; --dead-runs) dead=1 ;;
    *) echo "usage: docker-reclaim.sh [--dry-run] [--auto] [--deep] [--stop] | --dead-runs" >&2; exit 64 ;;
  esac
done
if [ "$dead" -eq 1 ] && [ "$#" -ne 1 ]; then
  echo "docker-reclaim: --dead-runs stands alone" >&2; exit 64
fi
if [ "$stop" -eq 1 ] && [ "$deep" -eq 1 ]; then
  echo "docker-reclaim: --stop keeps the dev data; it does not combine with --deep" >&2; exit 64
fi

img_unused="${KIT_IMAGE_UNUSED:-168h}"
for knob in KIT_BUILDCACHE_UNUSED:"$bc_unused" KIT_IMAGE_UNUSED:"$img_unused"; do
  if ! printf '%s' "${knob#*:}" | grep -E '^([0-9]+[hms])+$' >/dev/null; then
    echo "docker-reclaim: ${knob%%:*} must look like 72h / 90m / 2h30m (got '${knob#*:}')" >&2; exit 64
  fi
done

if [ "$auto" -eq 1 ] && [ -n "$(find "$stamp" -mmin -1440 2>/dev/null)" ]; then
  echo "docker-reclaim: skipped (ran within 24h)"; exit 0
fi
if ! docker info >/dev/null 2>&1; then
  if [ "$auto" -eq 1 ]; then echo "docker-reclaim: skipped (docker not running)"; exit 0; fi
  echo "docker-reclaim: docker is not reachable" >&2; exit 1
fi

if [ "$dead" -eq 1 ]; then
  # alive <run>: 0 when the label names a live process, or is not a pid at all (cannot be judged, so it is kept).
  alive() { case "$1" in '' | *[!0-9]*) return 0 ;; esac; ps -p "$1" >/dev/null 2>&1; }
  run_key="dev.$proj.run"; gone_c=0; gone_n=0; rc=0
  for id in $(docker ps -a -q --filter "$owner"); do
    info="$(docker inspect -f 'r={{index .Config.Labels "'"$run_key"'"}} s={{index .Config.Labels "dev.'"$proj"'.stack"}} l={{index .Config.Labels "dev.'"$proj"'.lifecycle"}}' "$id" 2>/dev/null)" || continue
    run="${info#r=}"; run="${run%% s=*}"; stk="${info#* s=}"; stk="${stk%% l=*}"; lc="${info##* l=}"
    if [ -z "$run" ] || alive "$run"; then continue; fi  # a container with no run label, or a live run, is kept
    [ -z "$lc" ] || [ "$stk" = e2e ] || [ "$stk" = test ] || continue  # an idle-stopped dev container keeps its layer for `up`
    if docker rm -f "$id" >/dev/null 2>&1; then gone_c=$((gone_c + 1)); else echo "docker-reclaim: failed to remove container $id" >&2; rc=1; fi
  done
  # after the containers: a network is judged by what it holds now
  for id in $(docker network ls -q --filter "$owner"); do
    info="$(docker network inspect -f 'r={{index .Labels "'"$run_key"'"}} n={{len .Containers}}' "$id" 2>/dev/null)" || continue
    run="${info#r=}"; run="${run%% n=*}"
    [ "${info##* n=}" = 0 ] || continue
    [ -z "$(docker ps -a -q --filter "network=$id")" ] || continue  # FB-1377: a kept, exited container still points at it
    [ -z "$run" ] || { ! alive "$run" || continue; }
    err="$(docker network rm "$id" 2>&1 >/dev/null)" && { gone_n=$((gone_n + 1)); continue; }
    case "$err" in *"not found"*|*"No such network"*) ;; *) echo "docker-reclaim: failed to remove network $id" >&2; rc=1 ;; esac
  done
  echo "docker-reclaim: dead runs: removed $gone_c containers, $gone_n networks"
  exit "$rc"
fi

rc=0
# FB-922: --auto claims its 24h stamp BEFORE it removes anything, so a run started meanwhile skips instead of racing this
# one; a run that ends red drops the claim again (the stamp is only kept for a green run, as before).
[ "$dry" -eq 0 ] && [ "$auto" -eq 1 ] && stamp_touch "$stamp"
uniq_ids() { sed '/^$/d' | sort -u; }
count() { [ -n "$1" ] && printf '%s\n' "$1" | wc -l | tr -d ' ' || echo 0; }
minus() { # minus <list> <drop>: the lines of <list> that are not in <drop>
  if [ -z "$2" ]; then printf '%s\n' "$1"; else printf '%s\n' "$1" | grep -vxF -f <(printf '%s\n' "$2") || true; fi
}

# --- --stop: the running containers of THIS project (owner label) stop first; the lists below then see them stopped ---
running_c=""
if [ "$stop" -eq 1 ]; then
  running_c="$(docker ps -q --filter "$owner" --filter status=running | uniq_ids)"
  # shellcheck disable=SC2086  # ids are plain hex tokens, one per line
  if [ "$dry" -eq 1 ]; then
    echo "docker-reclaim: would stop $(count "$running_c") running containers"
  elif [ -z "$running_c" ]; then
    echo "docker-reclaim: stopped 0 running containers"
  elif docker stop $running_c >/dev/null; then
    echo "docker-reclaim: stopped $(count "$running_c") running containers"
  else
    echo "docker-reclaim: failed to stop running containers" >&2; rc=1
  fi
fi

# --- what goes (every list call carries the owner label) ---
if [ "$deep" -eq 1 ]; then
  e2e_c="$(docker ps -a -q --filter "$owner" --filter "$stack_label=e2e")"
else
  e2e_c="$(docker ps -a -q --filter "$owner" --filter "$stack_label=e2e" --filter status=exited --filter status=created --filter status=dead)"
fi
stopped_c="$(docker ps -a -q --filter "$owner" --filter status=exited --filter status=created --filter status=dead)"
# A container with a lifecycle label stays unless its stack is test or e2e (an idle-stopped dev container keeps its layer
# for `up`). These list calls carry the owner label too; --stop's stopped ones are read here, after the stop.
lifecycle_c="$(docker ps -a -q --filter "$owner" --filter "$lifecycle_label" | uniq_ids)"
te_c="$(printf '%s\n%s\n' "$(docker ps -a -q --filter "$owner" --filter "$stack_label=test")" \
  "$(docker ps -a -q --filter "$owner" --filter "$stack_label=e2e")" | uniq_ids)"
keep_c="$(minus "$lifecycle_c" "$te_c" | uniq_ids)"
stopped_c="$(minus "$stopped_c" "$keep_c" | uniq_ids)"
containers="$(printf '%s\n%s\n' "$e2e_c" "$stopped_c" | uniq_ids)"
# a dry run stopped nothing: the running ones it would have stopped still count as going (a lifecycle one is stopped, not removed)
[ "$stop" -eq 1 ] && [ "$dry" -eq 1 ] && containers="$(printf '%s\n%s\n' "$containers" "$(minus "$running_c" "$keep_c")" | uniq_ids)"

# FB-1357: two reclaims at once list the same unused objects and one removes them first; a missing object is the goal state of
# a reclaim, so a daemon line saying it is gone is no failure. gone_last = the gone lines of the last remove (one per id, as
# `docker rm -f a b c` answers); the caller keeps them out of its removed count. Any other line (or a failed call with no
# line at all) is still a failure: it is printed and sets rc=1. An image a newer image is built on, or a container took in
# the meantime, is kept: one note, no failure, and (like a gone one) not counted as removed by this run. Returns 0 only when
# every object went.
gone_last=0
remove() { # remove <what> <docker args...>; ids come from the labelled lists only
  local what="$1" err line bad=0; shift
  gone_last=0
  err="$("$@" 2>&1 >/dev/null)" && return 0
  while IFS= read -r line; do
    [ -n "$line" ] || continue
    case "$line" in
      *"No such container"*|*"No such image"*|*"unrecognized image ID"*|*"not found"*) gone_last=$((gone_last + 1)) ;;
      *"dependent child images"*|*"is using its referenced image"*|*"being used by running container"*)
        echo "docker-reclaim: kept $what (in use)" >&2; gone_last=$((gone_last + 1)) ;;
      *) echo "$line" >&2; bad=1 ;;
    esac
  done <<<"$err"
  if [ "$bad" -eq 1 ] || [ "$gone_last" -eq 0 ]; then echo "docker-reclaim: failed to remove $what" >&2; rc=1; fi
  return 1
}
raced_c=0; raced_i=0

# Containers go first, so their volumes become "dangling" (dry-run therefore undercounts test volumes).
if [ "$dry" -eq 0 ] && [ -n "$containers" ]; then
  # shellcheck disable=SC2086  # ids are plain hex tokens, one per line
  remove containers docker rm -f $containers
  raced_c=$gone_last
fi

if [ "$deep" -eq 1 ]; then
  e2e_v="$(docker volume ls -q --filter "$owner" --filter "$stack_label=e2e")"
else
  e2e_v="$(docker volume ls -q --filter "$owner" --filter "$stack_label=e2e" --filter dangling=true)"
fi
test_v="$(docker volume ls -q --filter "$owner" --filter "$stack_label=test" --filter dangling=true)"
dev_v=""
[ "$deep" -eq 1 ] && dev_v="$(docker volume ls -q --filter "$owner" --filter "$stack_label=dev" --filter dangling=true)"
# a class=data volume is never removed, whatever its stack label says, not even by --deep
data_v="$(docker volume ls -q --filter "$owner" --filter "$class_data" | uniq_ids)"
volumes="$(printf '%s\n%s\n%s\n' "$e2e_v" "$test_v" "$dev_v" | uniq_ids)"
volumes="$(minus "$volumes" "$data_v" | uniq_ids)"

# MB freed: sizes of the volumes that go (one read-only df call, only when there are any).
mb=0
if [ -n "$volumes" ]; then
  sizes="$(docker system df -v --format '{{range .Volumes}}{{.Name}} {{.Size}}
{{end}}' 2>/dev/null || true)"
  mb="$(awk '
    NR == FNR { want[$1] = 1; next }
    ($1 in want) {
      v = $2; u = v; sub(/^[0-9.]+/, "", u); sub(/[A-Za-z]+$/, "", v)
      f = (u == "kB" || u == "KB") ? 0.001 : (u == "MB") ? 1 : (u == "GB") ? 1000 : (u == "TB") ? 1000000 : 0
      t += v * f
    }
    END { printf "%d", t + 0.5 }' <(printf '%s\n' "$volumes") - <<<"$sizes")"
fi

if [ "$dry" -eq 0 ] && [ -n "$volumes" ]; then
  # FB-954: another lane's e2e / test run may hold a volume while this one reclaims; docker refuses it as "in use". That is
  # not a failure of this run: one warning line naming it, the volume stays. One rm per id, so a busy volume does not stop
  # the rest and any other error keeps its failure (exit 1).
  for id in $volumes; do
    err="$(docker volume rm -f "$id" 2>&1 >/dev/null)" && continue
    case "$err" in
      *"volume is in use"*) echo "docker-reclaim: skipped volume $id (in use by a running container)" >&2 ;;
      *) echo "docker-reclaim: failed to remove volume $id" >&2; rc=1 ;;
    esac
  done
fi

# Networks: labelled ones with no endpoint left (--deep: every e2e one regardless). Evaluated after the container removal.
networks=""
for id in $(docker network ls -q --filter "$owner"); do
  info="$(docker network inspect -f '{{index .Labels "dev.'"$proj"'.stack"}} {{len .Containers}}' "$id" 2>/dev/null)" || continue
  case "$info" in "e2e "*) [ "$deep" -eq 1 ] || [ "${info#e2e }" = 0 ] || continue ;; *" 0") ;; *) continue ;; esac
  [ -z "$(docker ps -a -q --filter "network=$id")" ] || continue  # FB-1377: a kept, exited container still points at it
  networks="$networks$id
"
done
networks="$(printf '%s' "$networks" | uniq_ids)"
if [ "$dry" -eq 0 ] && [ -n "$networks" ]; then
  # FB-922: a parallel run may have removed the same network between our list and our rm; "not found" is the goal reached,
  # not a failure. One rm per id, so one lost race does not hide another id's real error.
  for id in $networks; do
    err="$(docker network rm "$id" 2>&1 >/dev/null)" && continue
    case "$err" in *"not found"*|*"No such network"*) ;; *) echo "docker-reclaim: failed to remove networks" >&2; rc=1 ;; esac
  done
fi

# Images: per-checkout test images of a checkout that is gone. In scope only with ALL THREE labels owner, stack=test and
# ns=<8 hex>; gone = no `worktree` line of this checkout's `git worktree list --porcelain` hashes to that ns (the same
# derivation as wt-env.sh: first 8 hex of shasum of the checkout's top path). Never a name or tag pattern, never prune.
# Refused: a worktree list that fails or is empty (skip line, nothing removed); an image a container still references
# (kept, counted). The ns label is stamped by the project's own image build.
ns_label="dev.$proj.ns"
images=""; img_kept=0; dang_seen=""
# Dangling (untagged) images carrying the owner label (FB-504): no checkout test applies to them, so they go whatever
# the worktree list says; an image a container still references is kept and counted. One `docker image rm` each.
for id in $(docker images -q --filter dangling=true --filter "$owner" | uniq_ids); do
  dang_seen="$dang_seen$id
"
  if [ -n "$(docker ps -a -q --filter "ancestor=$id")" ]; then img_kept=$((img_kept + 1)); continue; fi
  images="$images$id
"
done
wt_paths="$(git -C "$root" worktree list --porcelain 2>/dev/null | sed -n 's/^worktree //p')"
if [ -z "$wt_paths" ]; then
  echo "docker-reclaim: images skipped (cannot list this checkout's worktrees)"
else
  live_ns=""
  while IFS= read -r w; do live_ns="$live_ns$(printf %s "$w" | shasum | cut -c1-8)"$'\n'; done <<<"$wt_paths"
  for id in $(docker image ls -q --filter "$owner" --filter "$stack_label=test" --filter "label=$ns_label" | uniq_ids); do
    if printf '%s' "$dang_seen" | grep -x "$id" >/dev/null; then continue; fi  # already judged as dangling
    ns="$(docker image inspect -f '{{index .Config.Labels "'"$ns_label"'"}}' "$id" 2>/dev/null)" || continue
    printf '%s' "$ns" | grep -E '^[0-9a-f]{8}$' >/dev/null || continue
    if printf '%s' "$live_ns" | grep -x "$ns" >/dev/null; then continue; fi
    if [ -n "$(docker ps -a -q --filter "ancestor=$id")" ]; then img_kept=$((img_kept + 1)); continue; fi
    images="$images$id
"
  done
fi
images="$(printf '%s' "$images" | uniq_ids)"
if [ "$dry" -eq 0 ]; then
  for id in $images; do remove "image $id" docker image rm "$id"; raced_i=$((raced_i + gone_last)); done
fi

# Aged images: this project's own images (owner label, any stack) older than $img_unused that no container uses, except the
# newest image of each repository, so the next run does not rebuild from nothing. `image ls` lists newest first, so the first
# row of a repository is its newest image (any age, any use); an image tagged in several repositories stays when it is the
# newest of any one. Removed by repository:tag (an image with two tags refuses an id without force), never a prune; an image
# without the owner label is never listed. A failed `until` listing (an old daemon) removes nothing and says so.
aged=""
if old_ids="$(docker image ls -q --filter "$owner" --filter "until=$img_unused" 2>/dev/null | uniq_ids)"; then
  if [ -n "$old_ids" ]; then
    aged="$(awk '
      NR == FNR { old[$1] = 1; next }
      NF < 3 || $2 == "<none>" { next }
      { if (!($1 in refs)) order[++n] = $1
        refs[$1] = refs[$1] " " $2 ":" $3; repos[$1] = repos[$1] " " $2
        if (!($2 in newest)) newest[$2] = $1 }
      END { for (i = 1; i <= n; i++) {
              id = order[i]; ok = (id in old); m = split(repos[id], r, " ")
              for (j = 1; ok && j <= m; j++) if (newest[r[j]] == id) ok = 0
              if (ok) print id refs[id] } }' \
      <(printf '%s\n' "$old_ids") - <<<"$(docker image ls --filter "$owner" --format '{{.ID}} {{.Repository}} {{.Tag}}' 2>/dev/null)")"
  fi
else
  echo "docker-reclaim: aged images skipped (docker image ls --filter until failed)"
fi
aged_ok=""
while read -r id refs; do
  [ -n "$id" ] || continue
  if grep -xF "$id" >/dev/null <<<"$images"; then continue; fi  # the steps above judged it already
  if [ -n "$(docker ps -a -q --filter "ancestor=$id")" ]; then img_kept=$((img_kept + 1)); continue; fi
  aged_ok="$aged_ok$id $refs
"
done <<<"$aged"
aged_ok="$(printf '%s' "$aged_ok" | sed '/^$/d')"
while read -r id refs; do
  [ -n "$id" ] || continue
  read -r -a ref_list <<<"$refs"
  if [ "$dry" -eq 1 ]; then echo "docker-reclaim: would remove image ${ref_list[*]} (unused, older than $img_unused, a newer one stays)"; continue; fi
  if remove "image ${ref_list[*]}" docker image rm "${ref_list[@]}"; then
    echo "docker-reclaim: removed image ${ref_list[*]} (unused, older than $img_unused, a newer one stays)"
  else
    raced_i=$((raced_i + 1))
  fi
done <<<"$aged_ok"

verb="removed"; [ "$dry" -eq 1 ] && verb="would remove"
kept_note=""; [ "$img_kept" -gt 0 ] && kept_note=", kept $img_kept images in use"
echo "docker-reclaim: $verb $(($(count "$containers") - raced_c)) containers, $(count "$volumes") volumes, $(count "$networks") networks, $(($(count "$images") + $(count "$aged_ok") - raced_i)) images, ~${mb} MB freed${kept_note}"

# --- bounded global build-cache prune (D-3): the only command here that is not label-scoped ---
bc_cmd=(env -u BUILDX_BUILDER docker builder prune --all --force --filter "until=$bc_unused")
if [ "$stop" -eq 1 ]; then
  echo "docker-reclaim: build cache prune skipped (--stop: unscoped, never at a stop)"
elif [ "$dry" -eq 1 ]; then
  echo "docker-reclaim: would run (at most once per 24h): ${bc_cmd[*]}"
elif [ -n "$(find "$bc_stamp" -mmin -1440 2>/dev/null)" ]; then
  echo "docker-reclaim: build cache prune skipped (ran within 24h)"
elif "${bc_cmd[@]}" >/dev/null; then
  stamp_touch "$bc_stamp"
  echo "docker-reclaim: build cache pruned (entries unused > $bc_unused)"
else
  echo "docker-reclaim: build cache prune failed" >&2; rc=1
fi

if [ "$dry" -eq 0 ] && [ "$auto" -eq 1 ] && [ "$rc" -ne 0 ]; then
  rm -f "$stamp"
fi
exit "$rc"
