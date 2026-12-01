# Rename the bennu item kind to health, add a glossary

Bead: burger-ail. Status: draft for approval.

## Why

GhostofGoes asked why burger has a `bennu/` folder. It holds every item whose only job is in-VM
health checks: 6 of the 10 on main are bennu items, 4 are not (caldera, HELICS/ot-sim, ot-sim
pins, a generic Modbus check), and PR #38 adds 6 CherryMountain Brewery items that have no bennu
at all. `kind: bennu` has no behavior of its own (items.py:132 only forbids `expect_invalid`). The
name describes one range's field devices, not what the items do. Land before PR #38 merges so its
author rebases onto the new layout.

## Approaches (picked: A)

- **A (picked):** rename the kind and its folder to what the items do, `health`, the same way
  `components/` (scorch) and `apps/` (app) are named; add a glossary; fix the docs that are wrong.
- B: folders per range (waterway/, soap/, brew/, common/) with `kind` deciding behavior: much more
  churn, and shared items need a home.
- C: docs and glossary only: leaves the folder that prompted the question.

## Design

- `kind: bennu` becomes `kind: health`; `bennu/` becomes `health/`; refs `bennu/<name>` become
  `health/<name>` in every switchboard, test and doc.
- One table in `items.py` maps each kind to its folder (`scorch: components`, `app: apps`,
  `health: health`). `KINDS`, cli's `KIND_DIR`, `scripts/docs_hooks.py`'s titles and the tests read
  it instead of keeping their own copies (four today).
- A ref or kind that still says `bennu` fails at load with the new name in the message
  (`bennu/x is now health/x`; `kind: bennu is now kind: health`), so a board or item written before
  the rename, such as PR #38's, says how to fix itself. No silent alias.
- `burger new health <name>` (template `templates/health.yaml`, without the unused `config: {}`).
- Not renamed (they are about bennu): `src/burger/bennu.py`, the board key `bennu:`, the manifest
  key, route `bennu_nodes`, `burger bennu-check`, the `bennu` switchboard, the health pseudo-row
  `bennu`.
- Docs: a `docs/glossary.md` (item, kind, component, app, health item, switchboard/board, route,
  check type, probe, SCORCH, bennu) linked from mkdocs nav and README; fix docs/items.md (kinds,
  "bennu config"), docs/index.md and README (item definition), docs/run-book.md:66 (health is
  every non-advisory item's verify, not just bennu/), and the route lists that name only
  waterway, soap and site (docs/items.md, docs/switchboards.md, templates/scorch.yaml).
- The other overloaded names the survey found (app, scorch, check, route/routes/route:, type per
  kind, scripts/ and assets/ mixes) become beads, not part of this change.

## Proof

- Before moving anything: the full test suite and every golden pass on main and are kept as the
  pin. Rendered scenarios and topologies contain no item refs, so the goldens must be byte-identical
  after the rename; any golden change is a bug.
- New tests: the `bennu/` ref and `kind: bennu` errors; `burger new health`; the kind table drives
  `burger list`.
- `burger check` passes for every switchboard (`burger list` names them).
- ub-mode bars on the functions touched: crapper under 10, dryer below 0.8, and mutator on the
  changed lines only (`mutator --lines`, from `git diff -U0` hunks; the user's global rule), 0
  survivors. The Makefile's `mutate` target (`mutator -s src`, whole tree) changes to that
  changed-lines run against a `BASE` (default `main`).

## Sequence

1. Kind table + error messages + tests (old layout still in place).
2. `git mv bennu health`, refs in boards/tests, template; goldens unchanged.
3. Docs and glossary.
4. Quality bars; commits in that order; push to main with the user's yes; then a comment on
   PR #38 telling its author what to rename (with the user's yes).
