# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# The repo's one test Postgres, shared by every checkout (scripts/kit/testdb.sh, compose file .devkit/compose.testdb.yaml).
# Usable after one seed line: add `TESTDB_PORT=<a port of the block>` to config/ports.env (never to KIT_WT_PORT_VARS: a worktree
# would get a second server); without it `kit-testdb-up` refuses with `next: add TESTDB_PORT to config/ports.env`, and
# preflight's testdb.up row passes the repo by (it does not use this server, DK-173).
# Never part of `make check` or `check-full`: a unit that needs a database (needs: db) is slow and runs in check-full, and the
# unit's own recipe or its Go tests (go/testdb) reach the server through TESTDB_URL, exported below when TESTDB_PORT is set (DK-434).
# A checkout's databases all start with TESTDB_PREFIX (wt-env.sh prints it); `testdb.sh clone <template>` makes the checkout's one
# from a template.
# TESTDB_URL is the admin DSN of this server: user postgres, no password (compose.testdb.yaml: POSTGRES_HOST_AUTH_METHOD=trust),
# database postgres, on 127.0.0.1:$TESTDB_PORT. `?=`: a repo's own TESTDB_URL (environment, command line or its own mk) wins.
# TESTDB_PORT unset: nothing is exported, the repo does not use this server.
# kit-testdb-up      start the server if it is not healthy (first `docker-reclaim.sh --dead-runs`)
# kit-testdb-down    take the compose project <project>-testdb down
# kit-testdb-sweep   drop the databases of checkouts that no longer exist; a live checkout's stay
# kit-testdb-status  up or down
# kit-testdb-reap-idle  stop the server when no client has connected for KIT_DEV_IDLE_H hours (default 2; DRY=1 to preview); wt-reap runs it
# No name here matches a heavy or dev pattern of the GNUmakefile: all five run bare, take no queue slot and start no test.
# The server is never stopped at the end of a run: every checkout of the repo shares it. An idle one is stopped by reap-idle, and
# preflight's testdb.up row (or kit-testdb-up) raises it again on the next run.
.PHONY: kit-testdb-up kit-testdb-down kit-testdb-sweep kit-testdb-status kit-testdb-reap-idle

ifneq ($(strip $(TESTDB_PORT)),)
export TESTDB_URL ?= postgres://postgres@127.0.0.1:$(strip $(TESTDB_PORT))/postgres
endif

kit-testdb-up: ## Start this repo's test Postgres (TESTDB_PORT in config/ports.env; idempotent)
	@bash scripts/kit/testdb.sh up

kit-testdb-down: ## Take this repo's test Postgres down
	@bash scripts/kit/testdb.sh down

kit-testdb-sweep: ## Drop the test databases of checkouts that are gone; a live checkout's are kept
	@bash scripts/kit/testdb.sh sweep

kit-testdb-status: ## Is this repo's test Postgres up
	@bash scripts/kit/testdb.sh status

kit-testdb-reap-idle: ## Stop this repo's test Postgres if no client connected for KIT_DEV_IDLE_H hours (DRY=1 to preview)
	@bash scripts/kit/testdb.sh reap-idle $(if $(DRY),--dry-run)
