# Routes

`routes/<name>.yaml` says which topology a switchboard runs on and what items
can ask of it.

| Route | Topology | Notes |
|---|---|---|
| `waterway` | topologies repo, `waterway/` | the default rig; RTUs `rtu-1`.. |
| `soap` | topologies repo, `soap/` | runs without `ignition`, `netmonitor` and `attacker`, so only `bennu.qc2` is needed |
| `mitm` | topologies repo, `mitm/` | lean waterway derivative with its own `kali`; the `ettercap` board runs here. Needs the topologies PR that adds `mitm/` merged to main (sync archives main) |
| `site` | `BURGER_SITE_TOPOLOGY` and `BURGER_SITE_SCENARIO` | your own rig; never rewritten or copied |
| `waterway-arm64` | `BURGER_ARM64_RANGE` (default `/Users/ryanadams/git/phenix-waterway-range`), `topologies/waterway-arm64/` | Apple Silicon rig; never rewritten or copied; images are the route's `images` list, so use `burger preflight --route waterway-arm64 --linux-only`; board `arm64` |
| `brew-ci`, `brew-lite`, `brew-full` | `BURGER_BREW` (default `/phenix/topologies/cherrymountain-brewery`), `phenix-configs/topology-<variant>.yml` and `scenario-<variant>.yml` | the CherryMountain Brewery (GhostofGoes/brew), a range with no bennu: 5, 37 and 44 VMs; a [workflow directory](#workflow-directory-routes), never rewritten or copied; its own images, so `burger preflight --route brew-ci`; boards of the same names, see the [run book](run-book.md#the-cherrymountain-brewery-routes) |
| `brew-ci-arm64` | as `brew-ci` | `brew-ci` on an arm64 rig: the range's `-arm64` images (built with the range's `tools/arm64/build.sh`) and `arm64_base`; `burger run brew-ci --route brew-ci-arm64 --linux-only` |
| `mitm-arm64` | `BURGER_ARM64_RANGE`, `topologies/mitm-arm64/` | the `mitm` route on the arm64 range (kali-arm64 attacker; the Malcolm `blue` node is dropped); run a board on it with `burger check ettercap --route mitm-arm64` |

## arm64 routes

A route with an `image_map` is an arm64 range. Nodes burger injects (attacker,
monitor, trafficgen, caldera) get the mapped image (`kali.qc2` to
`kali-arm64.qc2`, and so on) and the hardware block the range's topologies use
(`cpu: host`, `machine: virt`, AAVMF firmware, xhci USB, `inject_partition: 2`).
With `arm64_base: true` the range's own nodes get them too, for a range whose
topology was written for amd64 (`brew-ci-arm64`); `arm64_base` needs an `image_map`.
Every board command takes `--route <name>` to run the board on a route other
than its own (the item must list the route in `routes:`); pass it on each step
you run by hand. `goart` comes from `assets/art/goart-arm64` on these routes
(`scripts/build-goart.sh arm64` builds it). A bennu build on an arm64 route is compiled
natively in a `linux/arm64` container (needs an arm64 docker host, such as the Lima VM). A deb
whose `Architecture` is not already `arm64` is relabelled (cpack hard-codes `amd64` until bennu #78
merges; the manifest records `relabel_needed`) and every arm64 deb is repacked without its
`Depends` line, which lists -dev packages the RTU images lack; the `fdleak` board runs one.

A route's `minimega_layer` names a Dockerfile the range builds on top of upstream
minimega. `waterway-arm64` points it at the range's `docker/minimega-arm64.Dockerfile`
(AAVMF firmware, qemu for x86 and arm guests, the `kvm` wrapper). A board run on a
minimega PR or branch on that route builds the PR as `burger/minimega-base:<sha12>`,
then builds the layer from a copy of its directory with its first `FROM` pointed at
that base, tagged `burger/minimega:<sha12>-<layer hash>`. The hash covers the files
of the layer's directory that the build copies (not `tmp/`), so editing the Dockerfile or
the `kvm` wrapper gives a new tag and a rebuild, and a plain `burger/minimega:<sha12>`
built by a board on another route is never mistaken for the layered one.

A route's `phenix_sed` names a sed script applied to sceptre-phenix's `docker/Dockerfile`
before a board on a phēnix PR or branch builds it. `waterway-arm64` points it at the range's
`docker/phenix-arm64.sed` (arm64 downloads and checksums). The tag is
`burger/phenix:<sha12>-<12 hex of the minimega image tag>`, or `-stock` without a board
minimega, so one phēnix commit over two minimegas never shares a tag.

## Workflow-directory routes

A `base` route with an `injects` directory names the files of a phēnix workflow directory
(`phenix-configs/`, `phenix-injects/`), the kind `phenix workflow apply -b <name>` turns
into an experiment. burger does not run `workflow apply` and stores none of the
directory's configs in phēnix: its experiment is the rendered topology and scenario with
its own SCORCH pipeline. So `render` does what `apply` leaves to the stored configs:

- `${BRANCH_NAME}` (and `${BRANCH_NAME:default}`) in the topology and scenario becomes
  the board's experiment name (`ebwes-<board>`); `$${BRANCH_NAME}` loses one `$` and
  stays text. No other `${NAME}` workflow variable is filled in.
- The route's `injects` directory is copied to `<phenix dir>/injects/<experiment>` at
  `up`, in place of the previous copy, and `/phenix/injects/${BRANCH_NAME}` in both
  documents points there. `up` fails before it changes the rig when the directory is
  missing. `injects` needs `base`.
- `spec.includeTopologies` is resolved from the topology's own directory: each entry is
  the `metadata.name` of a topology file under it, else a file path relative to it. The
  included nodes follow the topology's own in the order named, as in phēnix; a hostname
  that comes twice or an include that leads back to its includer is an error.
- A scenario app with `fromScenario: <name>` gets the `assetDir`, `metadata`, `hosts`,
  `disabled` and `runPeriodically` of the same-named app in the scenario file of that
  `metadata.name` under the scenario's directory, as phēnix copies them from a stored
  scenario. It is an error when no file has the name, when that scenario's
  `metadata.annotations.topology` does not list the route's topology (by the name it has
  in the directory), or when it has no app of that name.
- The mirror app's `mirrorBridge` becomes `phenix`. The workflow file (`phenix.yml`) is
  not read, so its `defaultBridge` does not apply and the experiment is on phēnix's
  default bridge; a mirror left on the range's bridge would see none of its VMs. The
  file's VLAN ids and VLAN range do not apply either: phēnix numbers the VLANs as for
  any other experiment.

Two files under the directory with the same `metadata.name` are an error when a
reference needs that name. Only `.yml` and `.yaml` files are read, and hidden ones are
not. The rendered documents have no include and no `fromScenario` left, so they need no
config stored in phēnix. A `base` route without `injects` (`site` and the arm64 routes) goes to
phēnix as it is, includes and all.

Topology asset paths `/phenix/topologies/<dir>` in the waterway and soap
documents are rewritten to `<phenix dir>/topologies/burger-<dir>`, so your own
copy is not touched.
