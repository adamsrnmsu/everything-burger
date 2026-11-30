# Glossary

The words burger uses, as the code uses them.

**Switchboard** (also **board**): `switchboards/<name>.yaml`: a route, the PRs to merge, the items to switch on. It runs as the phēnix experiment `ebwes-<name>`. See [switchboards](switchboards.md).

**Route**: `routes/<name>.yaml`: where a board's topology and scenario come from (a range such as waterway, soap or mitm, an arm64 range, or your own rig), plus what burger needs to know about it (its RTUs, provider, `bennu_nodes`). A board picks one with `route:` (and `--route` runs it on another); an item lists the routes it runs on with `routes:` (empty means validate-only, never run). See [routes](routes.md).

**Item**: One YAML file that a board switches on with `<ref>: on`. Its **kind** says what burger does with it, and its folder follows its kind:

| kind | folder | ref | what burger does with it |
|---|---|---|---|
| `scorch` | `components/` | `<name>` | a **SCORCH component** in the board's pipeline; `type` is the component type |
| `app` | `apps/` | `apps/<name>` | a **phēnix app** added to the scenario; `type` is the app name |
| `health` | `health/` | `health/<name>` | only its `verify` checks, run inside the VMs by the health run |

**type**: An item's `type` names the phēnix thing it switches on: the SCORCH component type for a `scorch` item, the phēnix app name for an `app` item (the item's own name when unset). A `health` item has none.

**Health item**: An item of kind `health`: checks that a range's services are up, for example that bennu field devices run, that a range's PLCs and SCADA listen, or that a pinned app bug stays fixed. Health checks are not only in health items: every item's `vm` checks run in the health run.

**Health run**: The SCORCH `cc` component every board gets. It runs the `vm`, `process` and `port` checks of every non-advisory item inside the VMs and retries until they pass or `--settle` runs out. An **advisory** item's checks run in a run of their own and report `advisory-FAIL` without failing the board.

**Check**: One entry in an item's `verify` list: a `vm` command, or one of the [check types](checks.md) (`files`, `pcap`, `json`, `csv`, `log`, `python`) that read what a run left behind. Not to be confused with `burger check`, which resolves and renders a board offline.

**Probe**: A host-side measurement a board names in `probes:` (code in `src/burger/probes/`).

**SCORCH**: phēnix's pipeline app. Three uses of the word, one thing: a board's items of kind `scorch` are its components, the scenario gets the `scorch` app that runs them, and `burger scorch` runs the pipeline.

**bennu**: sceptre-bennu, the RTU and field-device software of the waterway, soap and mitm ranges. The board key `bennu:` names a bennu source to build; a route's `bennu_nodes` are the VMs that get that build; `burger bennu-check` runs bennu's own test harness. A range need not run bennu at all.

**scripts/ and rig/**: `scripts/` holds the repository's own tooling (`docs_hooks.py`, `regen_goldens.py`, `mutate-changed.sh`, `build-goart.sh`). `rig/` holds what runs on the phēnix host: a board's host **services** (`services: [kafka]` runs `rig/kafka.sh start` on `up` and `stop` on `down`) and the scripts that run sets of boards (`run-pending.sh`, `groundtruth-run.sh`). `assets/` holds files staged into VMs.
