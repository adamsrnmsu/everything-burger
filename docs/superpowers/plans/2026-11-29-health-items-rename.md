# Rename the bennu item kind to health Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Items whose only job is in-VM health checks are `kind: health` in `health/`, the kind-to-folder mapping lives in one table, and the docs say what the code does.

**Architecture:** One `KIND_DIRS` table in `src/burger/items.py` drives loading, `burger list`, `burger new` and the docs hook. The rename is a `git mv` plus ref rewrites; rendered goldens prove no behavior changed.

**Tech Stack:** Python 3, pytest, mkdocs; unclebob's crapper, dryer, mutator.

**Spec:** `docs/superpowers/specs/2026-11-29-health-items-rename-design.md`

## Global Constraints

- New names: `kind: health`, folder `health/`, ref `health/<name>`, `burger new health`, template `src/burger/templates/health.yaml` (no `config: {}`).
- Old names fail at load with the new one in the message: `bennu/<x> is now health/<x>`, `kind: bennu is now kind: health`. No alias.
- Not renamed: `src/burger/bennu.py`, board key `bennu:`, manifest key `bennu`, route `bennu_nodes`, `burger bennu-check`, `switchboards/bennu.yaml`, the health pseudo-row `bennu`.
- Goldens (`tests/golden/*.json`) are byte-identical before and after; a diff is a bug.
- Untracked files that are not this work (`switchboards/fuxa.yaml`, `skills/ub-mode/`) stay untouched and uncommitted.
- Mutation: `mutator --lines` on the changed lines of each changed `src/` file only, 0 survivors.
- Commit per task; push to main and the PR #38 comment wait for the user's yes.

## Review Focus

- A switchboard or override key still written `bennu/x` (PR #38 after rebase): load error names `health/x`. (Task 3 test.)
- An item file in `health/` that still says `kind: bennu`: error names `kind: health`. (Task 3 test.)
- `burger new health foo` then `burger check`: the new item loads from `health/`. (Task 3 test.)
- `expect_invalid` on a health item is still refused (items.py `_check_expect_invalid`). (Task 3: existing test, renamed kind.)
- mkdocs `--strict` build still lists the three item folders with their titles. (Task 4 step.)

---

### Task 1: Pin

- [ ] **Step 1:** On main, `make test` (with `BURGER_TOPOLOGIES` set to a sceptre-phenix-topologies checkout, as CI does) → all pass. Record the count.
- [ ] **Step 2:** `sha256sum tests/golden/*.json > /tmp/burger-goldens.sha256` (outside the repo).
- [ ] **Step 3:** `for b in $(./burger list --names); do ./burger check $b; done` (or the list command's equivalent) → every board renders; record failures that exist before the change.

### Task 2: One kind table

**Files:** Modify `src/burger/items.py` (`KINDS`, `all_items`, `load_item` default dir), `src/burger/cli.py` (`KIND_DIR`, `new` choices), `scripts/docs_hooks.py` (`KINDS`); Test: `tests/test_items.py`, `tests/test_cli.py`.

**Interfaces:**
- Produces: `items.KIND_DIRS: dict[str, str]` = `{"scorch": "components", "app": "apps", "bennu": "bennu"}` (renamed in Task 3), `items.KINDS = tuple(KIND_DIRS)`; `items.KIND_TITLES: dict[str, str]` for the docs hook (`"SCORCH components"`, `"phēnix apps"`, `"bennu"`).

- [ ] **Step 1:** Replace `tests/test_items.py`'s own kind/dir dict (around line 190) with `items.KIND_DIRS`; add `test_all_items_reads_every_kind_dir` (a temp root with one item per kind dir; `all_items` returns all three refs, components bare, others `dir/stem`).
- [ ] **Step 2:** `make test` → the new test FAILS only if `all_items` ignores the table (write it to fail: assert against a temp dir named by the table).
- [ ] **Step 3:** Implement: `KIND_DIRS`, `KINDS = tuple(KIND_DIRS)`, `all_items` loops `KIND_DIRS` (components bare), cli `KIND_DIR` and docs_hooks `KINDS` import from `items`.
- [ ] **Step 4:** `make test` → PASS; goldens sha256 unchanged.
- [ ] **Step 5:** Commit `refactor(items): one table maps each kind to its folder`.

### Task 3: bennu becomes health

**Files:** `git mv bennu health`; `git mv src/burger/templates/bennu.yaml src/burger/templates/health.yaml`; modify every item in `health/` (`kind: health`), `src/burger/items.py` (table, `_check_header`, `_check_expect_invalid`, `load_item`), every `switchboards/*.yaml` and test with a `bennu/` ref (about 200 lines: sed `s#\bbennu/#health/#` only on item refs, then review the diff), `pyproject.toml` package data if it lists the template; Test: `tests/test_items.py`, `tests/test_cli.py`.

- [ ] **Step 1: Failing tests:** `test_old_bennu_ref_names_health` (`load_item("bennu/field-device", s)` raises `BurgerError` matching `bennu/field-device is now health/field-device`); `test_old_kind_names_health` (an item with `kind: bennu` raises matching `kind: bennu is now kind: health`); `test_new_health_item` (`burger new health zz` writes `health/zz.yaml` that loads with kind `health`).
- [ ] **Step 2:** `make test` → those three FAIL.
- [ ] **Step 3:** Implement the moves, the table entry `"health": "health"`, the two messages (in `load_item` before the path lookup, and in `_check_header` before the KINDS check), `_check_expect_invalid` on `"health"`, the ref rewrites in boards and tests, the template rename.
- [ ] **Step 4:** `make test` → PASS; `sha256sum -c /tmp/burger-goldens.sha256` → all OK; every board `burger check`s as in Task 1.
- [ ] **Step 5:** Commit `refactor!: rename the bennu item kind and folder to health`, body listing what is not renamed and the PR #38 migration (`git mv bennu/brew-* health/`, `kind: health`, `bennu/` -> `health/` in its boards).

### Task 4: Docs and glossary

**Files:** Create `docs/glossary.md`; modify `mkdocs.yml` (nav), `README.md`, `docs/index.md`, `docs/items.md`, `docs/run-book.md` (health line ~66), `docs/switchboards.md`, `docs/coverage.md`, `docs/verify.md`, `docs/routes.md`, `docs/limitations.md`, `docs/files.md`, `src/burger/templates/scorch.yaml` (route list), `skills/using-burger/SKILL.md` (`burger new scorch|app|health`).

- [ ] **Step 1:** Glossary entries, one or two sentences each, matching the code: item, kind (scorch, app, health), component, app, health item, switchboard (board), route (and the `routes:`/`route:` keys), check type, probe, SCORCH, bennu (the RTU software; `bennu:` board key; `bennu_nodes`).
- [ ] **Step 2:** Fix: item definition (README, index); items.md kinds and drop "bennu config"; run-book: health runs every non-advisory item's `verify`; route lists name all six routes on main (waterway, waterway-arm64, mitm, mitm-arm64, soap, site).
- [ ] **Step 3:** `mkdocs build --strict` → clean; `grep -rn "bennu/" docs README.md skills src` → only historical `docs/superpowers/*` hits.
- [ ] **Step 4:** Commit `docs: glossary, and health items in place of bennu items`.

### Task 5: Quality bars and the changed-lines mutate target

**Files:** `Makefile` (`mutate`).

- [ ] **Step 1:** `mutate` runs mutator on the changed lines against `BASE ?= main`: for each changed `src/**/*.py`, lines from `git diff -U0 $(BASE) -- <file>`, `mutator --lines <n,...> <file>` (a small loop in the Makefile or `scripts/mutate-changed.sh`).
- [ ] **Step 2:** `make crap` → every function touched under 10; `make dry` → nothing at 0.8 or above in touched code; `make mutate BASE=<main before Task 2>` → 0 survivors (kill with tests or delete dead code).
- [ ] **Step 3:** Commit `build: mutate only the changed lines`.

### Task 6: Land (each step waits for the user's yes)

- [ ] **Step 1:** Push the commits to main.
- [ ] **Step 2:** Comment on PR #38: the rename and the three-line migration from Task 3's commit body.
- [ ] **Step 3:** Close bead burger-ail; file beads for the other overloaded names (app, scorch, check, route/routes/route:, type per kind, scripts/ and assets/ mixes).
