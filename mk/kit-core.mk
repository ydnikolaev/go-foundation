# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Core gate: the live workaround markers are listed. `copier update` exits 0 even when a same-line local edit of a
# managed file leaves inline conflict markers behind: preflight's git.conflict row (.devkit/preflight.d/core.ini) stops every
# entry on such a file before any target starts (#once-per-gate), so kit-check no longer scans for them.

# No `$(shell)` at parse time (make 4.4 expands every exported command-line variable for each one): the file list is
# found in the recipe.
CHECK_EXTRA += kit-check
CHECK_EXTRA += kit-harness
CHECK_EXTRA += kit-commands
CHECK_EXTRA += kit-workflows
CHECK_EXTRA += kit-test-grep
CHECK_EXTRA += kit-update-check

.PHONY: kit-check kit-harness kit-commands kit-workflows kit-test-grep kit-update-check

kit-check: ## live workaround markers are listed (conflict markers: preflight's git.conflict row)
	@if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then echo "kit-check: ok (workaround scan skipped: no git work tree)"; exit 0; fi; \
	git grep -I -n -o -E '^[[:blank:]]*(#|//|/\*|\*|--|;|<!--)[[:blank:]]*devkit-workaroun[d]: FB-[0-9]+' 2>/dev/null | sed 's/^\(.*\):\([0-9][0-9]*\):[^:]*: \(FB-[0-9]*\)$$/\3 \1:\2/' | \
	awk '{ id = $$1; n++; if (!(id in seen)) { seen[id] = 1; order[++k] = id } } \
	END { if (n) { s = ""; for (i = 1; i <= k; i++) s = s (i > 1 ? " " : "") order[i]; printf "kit-check: ok (%d live workaround(s): %s)\n", n, s } else print "kit-check: ok" }'

# The devkit CLI the kit targets call (`devkit rec`, `devkit doctor`); a repo or the CI names another.
KIT_DEVKIT ?= devkit

# The harness check: the project's own CLAUDE.md and rules agree with the platform and the repo (`devkit doctor`'s
# harness.* rows; a warn row exits 0). The rows skip themselves in a repo that is not a devkit repo. A missing devkit is
# an error, never a silent skip (the way kit-docs refuses).
KIT_HARNESS_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "harness: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-harness: ## project instructions agree with the platform's and the repo (harness.* rows; warn rows exit 0)
	@$(KIT_HARNESS_NEED_DEVKIT); \
	$(KIT_DEVKIT) doctor --row harness.conflict --row harness.names --row harness.refs --row harness.restate --row harness.budget --row harness.gates --row harness.deny --row harness.a2a --row delivery.descriptor --row git.maintenance-lock --row skills.shape --row skills.plugin

# The citation check (`devkit guard verbs`): every devkit command, `make` target and repo path the managed texts (`.claude/rules`,
# `.devkit`) name exists, and every devkit command the project's own `.claude/workflows`, `.claude/skills` and `.claude/agents` name
# exists in the CLI's parser (a repo with none of these folders passes with `0 commands`). A missing devkit is an error, never a
# silent skip. standards/workflows.md section 6 lists the roots and the `<!-- verbs: skip -->` mark.
KIT_COMMANDS_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "commands: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-commands: ## devkit commands, make targets and paths the managed texts name exist; the project's workflows, skills and agents name real commands (`devkit guard verbs`)
	@$(KIT_COMMANDS_NEED_DEVKIT); \
	$(KIT_DEVKIT) guard verbs

# The workflow check (FLOWKIT, REQ-15): every `.claude/workflows/<name>.js` has its `<name>.test.json` beside it and passes it against
# fake agents under node, no model tokens (`devkit workflow test`; a repo with no workflows passes with `0 workflows`, node not needed).
# A missing devkit is an error, never a silent skip.
KIT_WORKFLOWS_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "workflows: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-workflows: ## the project's workflow scripts keep the convention and pass their scenarios against fake agents (`devkit workflow test`)
	@$(KIT_WORKFLOWS_NEED_DEVKIT); \
	$(KIT_DEVKIT) workflow test

# The test-world refusal (WORLDS, REQ-17, R-317): a test file the change touches (and only that one) may not hold more sites that build a
# repo, a binary or a temp tree per test than at the base (scripts/kit/test-grep.py; no baseline file: an untouched file is never read).
# The base is ratchet.py's: KIT_RATCHET_BASE, else the merge-base with main (the only trunk).
kit-test-grep: ## a changed test file builds no more repos, binaries or temp trees per test than at its base (scripts/kit/test-grep.py)
	@python3 scripts/kit/test-grep.py

# The update check (GUARD, REQ-1): the hand steps this repo owes for the releases it took (the ack steps up to the base tag of its
# `_commit`; no step check runs, no network, nothing is written). Red while one is unacknowledged, with the line to run. No project
# is told apart from another here (guard 4). A missing devkit is an error, never a silent skip.
KIT_UPDATE_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "update: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-update-check: ## the hand steps owed for the releases this repo took (`devkit update --check --owed`); exit 1 while one is open
	@$(KIT_UPDATE_NEED_DEVKIT); \
	$(KIT_DEVKIT) update --check --owed

# This project's page of the host overview (`devkit overview`, standards/make.md §7): built first when missing or stale,
# then opened. OVERVIEW_FLAGS passes more flags (`--no-open` prints the page path only).
OVERVIEW_FLAGS ?=
.PHONY: devkit-overview
devkit-overview: ## Open this project's page of devkit overview
	$(KIT_DEVKIT) overview --project $(CURDIR) $(OVERVIEW_FLAGS)
