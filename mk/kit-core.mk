# managed by devkit — do not edit; fix upstream in ~/Developer/projects/devkit
# Core gate: the devkit-managed files are intact. `copier update` exits 0 even when a same-line local edit of a
# managed file leaves inline conflict markers behind; this gate keeps such a file from being committed green.

# No `$(shell)` at parse time (make 4.4 expands every exported command-line variable for each one): the file list is
# found in the recipe.
CHECK_EXTRA += kit-check
CHECK_EXTRA += kit-harness
CHECK_EXTRA += kit-commands
CHECK_EXTRA += kit-workflows

.PHONY: kit-check kit-harness kit-commands kit-workflows

kit-check: ## devkit-managed files carry no conflict markers; live workaround markers are listed
	@bad=$$(grep -lE '^(<<<<<<<|>>>>>>>)( |$$)' $(wildcard mk/kit-*.mk) $(wildcard .claude/rules/kit-*.md) $$(find scripts/kit .devkit -type f 2>/dev/null) /dev/null 2>/dev/null); \
	if [ -n "$$bad" ]; then echo "kit-check: conflict markers in managed files:" >&2; echo "$$bad" >&2; exit 1; fi; \
	if ! git rev-parse --is-inside-work-tree >/dev/null 2>&1; then echo "kit-check: ok (workaround scan skipped: no git work tree)"; exit 0; fi; \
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
	$(KIT_DEVKIT) doctor --row harness.conflict --row harness.names --row harness.refs --row harness.restate --row harness.budget --row harness.gates --row harness.a2a

# The command check: every devkit command the project's own `.claude/workflows`, `.claude/skills` and `.claude/agents` name exists
# in the CLI's parser (`devkit guard verbs`; a repo with none of these folders passes with `0 commands`). A missing devkit is
# an error, never a silent skip.
KIT_COMMANDS_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "commands: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-commands: ## devkit commands named in the project's workflows, skills and agents exist in the CLI (`devkit guard verbs`)
	@$(KIT_COMMANDS_NEED_DEVKIT); \
	$(KIT_DEVKIT) guard verbs

# The workflow check (FLOWKIT, REQ-15): every `.claude/workflows/<name>.js` has its `<name>.test.json` beside it and passes it against
# fake agents under node, no model tokens (`devkit workflow test`; a repo with no workflows passes with `0 workflows`, node not needed).
# A missing devkit is an error, never a silent skip.
KIT_WORKFLOWS_NEED_DEVKIT = set -- $(KIT_DEVKIT); command -v "$$1" >/dev/null 2>&1 || { echo "workflows: devkit not found (KIT_DEVKIT=$(KIT_DEVKIT)) · next: install devkit, or set KIT_DEVKIT" >&2; exit 1; }

kit-workflows: ## the project's workflow scripts keep the convention and pass their scenarios against fake agents (`devkit workflow test`)
	@$(KIT_WORKFLOWS_NEED_DEVKIT); \
	$(KIT_DEVKIT) workflow test

# This project's page of the host overview (`devkit overview`, standards/make.md §7): built first when missing or stale,
# then opened. OVERVIEW_FLAGS passes more flags (`--no-open` prints the page path only).
OVERVIEW_FLAGS ?=
.PHONY: devkit-overview
devkit-overview: ## Open this project's page of devkit overview
	$(KIT_DEVKIT) overview --project $(CURDIR) $(OVERVIEW_FLAGS)
