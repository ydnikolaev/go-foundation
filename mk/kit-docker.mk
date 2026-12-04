# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Docker hygiene: delete only what carries this project's label (dev.<project>.owner=<project>), never by name or
# port. The one unscoped step is the bounded build-cache prune inside the script (standards/docker.md).
# Wire `docker-reclaim-auto` into your e2e / test-stack targets: it is a silent no-op when docker is down.
# The reclaim script's own test is devkit's (tests/kit/docker-reclaim-cases.sh, run by test_docker_kit.py before each release), not a gate of this repo.
# docker-owners (light, read-only) checks that every container, volume and image this repo makes carries the owner, class
# and lifecycle labels, through the host tool, and passes it CHECK_EXTRA + CHECK_FULL (--check-items) so the tool refuses an
# e2e* item there; the tool absent: a loud skip, never a failure. `$(KIT_DOCKER_STACK)` is the
# prefix of a recipe that wraps a container test suite in the host stack runner: `$(KIT_DOCKER_STACK) -f compose.test.yaml
# -- <command>`; the runner absent: the recipe fails and the command does not run. Both tools run on the interpreter of the
# env for their PEP 723 header (kit-ports.mk's KIT_PYENV, scripts/kit/kit-pyenv.py: one env per dependency set, built once); the
# project is KIT_PROJECT from the environment, else .devkit/config.env.
CHECK_EXTRA += docker-owners

# The host tools. PEP 723 scripts: never a bare python3; uv absent => the recipe fails naming uv. Absent (a repo cloned to
# another machine) => docker-owners skips loudly, the stack prefix fails (it would run a test suite with no stack).
KIT_DOCKER_OWNERS_TOOL ?= $(HOME)/Developer/_ops/scripts/docker_owners.py
KIT_DOCKER_STACK_TOOL ?= $(HOME)/Developer/_ops/scripts/docker_stack.py
# Same defaults as kit-ports.mk (`?=`: the include order does not matter).
KIT_UV_DIRS ?= /opt/homebrew/bin /usr/local/bin $(HOME)/.local/bin
KIT_UV_CACHE ?= $(HOME)/.devkit/cache/uv

# The parity tier (check-docker, the root Makefile's seed) names this first: a project that has not filled CHECK_DOCKER gets
# a refusal, never a quiet repeat of check-full. Not in CHECK_EXTRA: only check-docker needs it. CHECK_DOCKER is tested by
# make's `$(if)` and never expanded into shell text.
KIT_DOCKER_NEED_MSG = CHECK_DOCKER names no target: add your container suite, or delete check-docker

# One line of shell text (shared by both wrappers). Needs $n (the message prefix) and $t (the tool path); sets $uv and $p.
# uv: PATH, else KIT_UV_DIRS (`env -i zsh -c` has no /opt/homebrew/bin). Project: KIT_PROJECT, else .devkit/config.env read
# as scripts/kit/leak-gate.sh reads it. Neither found: exit 1.
KIT_DOCKER_FIND = uv=$$(command -v uv || for d in $(KIT_UV_DIRS); do [ -x "$$d/uv" ] && { echo "$$d/uv"; break; }; done); [ -n "$$uv" ] || { echo "$$n: uv not found (PATH, $(KIT_UV_DIRS)); $$t runs through uv run" >&2; exit 1; }; p="$$KIT_PROJECT"; if [ -z "$$p" ] && [ -f .devkit/config.env ]; then p=$$(sed -n 's/^KIT_PROJECT=//p' .devkit/config.env | sed -n 1p | tr -d "\"'"); fi; [ -n "$$p" ] || { echo "$$n: KIT_PROJECT is not set (environment or .devkit/config.env); name the project" >&2; exit 1; };

# The stack prefix: `$(KIT_DOCKER_STACK) -f compose.test.yaml -- go test ./...` in a recipe. The script text is exported and
# run by `sh -c`, the recipe's own words are its arguments; the wrapped command's exit code passes through (exec).
KIT_DOCKER_STACK_SH = n=docker-stack; t="$(KIT_DOCKER_STACK_TOOL)"; if [ ! -f "$$t" ]; then echo "docker-stack: $$t not found; the command did NOT run" >&2; exit 1; fi; $(KIT_DOCKER_FIND) $(KIT_PYENV_GET) exec env -u VIRTUAL_ENV -u UV_PROJECT_ENVIRONMENT -u PYTHONPATH -u PYTHONHOME "$$py" "$$t" run --project "$$p" "$$@"
export KIT_DOCKER_STACK_SH
KIT_DOCKER_STACK = sh -c "$$KIT_DOCKER_STACK_SH" docker-stack

.PHONY: docker-owners docker-reclaim docker-reclaim-dry docker-reclaim-auto kit-docker-need

kit-docker-need:
	@$(if $(strip $(CHECK_DOCKER)),:,echo '$(KIT_DOCKER_NEED_MSG)' >&2; exit 2)

# make passes the gate's item list to the host tool as ONE argument (--check-items); the tool refuses an e2e* item (an e2e
# goal belongs in CHECK_DOCKER, never in the light or the full gate). The list is expanded in the recipe, so a
# `CHECK_EXTRA +=` / `CHECK_FULL +=` written after this include counts. The items are plain target words: single-quoted.
docker-owners: ## Every container, volume and image this repo makes carries owner, class and lifecycle labels (read-only; skips loudly without the host tool)
	@n=docker-owners; t="$(KIT_DOCKER_OWNERS_TOOL)"; items='$(CHECK_EXTRA) $(CHECK_FULL)'; \
	if [ ! -f "$$t" ]; then echo "docker-owners: SKIPPED - $$t not found (no host docker tool on this machine); containers NOT verified"; exit 0; fi; \
	$(KIT_DOCKER_FIND) \
	$(KIT_PYENV_GET) \
	env -u VIRTUAL_ENV -u UV_PROJECT_ENVIRONMENT -u PYTHONPATH -u PYTHONHOME "$$py" "$$t" check --project "$$p" --check-items "$$items" .

docker-reclaim: ## Remove this project's stopped containers, unused volumes and networks (label-scoped; keeps class=data volumes and lifecycle-labelled dev containers)
	@bash scripts/kit/docker-reclaim.sh

docker-reclaim-dry: ## Show what docker-reclaim would remove, remove nothing
	@bash scripts/kit/docker-reclaim.sh --dry-run

docker-reclaim-auto: ## docker-reclaim at most once per 24h; skips silently when docker is down
	@bash scripts/kit/docker-reclaim.sh --auto
