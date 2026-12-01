# arm64 builds of the CherryMountain Brewery ci images, and a brew-ci-arm64 route

Bead: burger-dl3. Status: approved 2026-11-29.

## Why

Burger PR #38 (GhostofGoes) adds `brew-ci`, `brew-lite` and `brew-full` switchboards for the
CherryMountain Brewery range (GhostofGoes/brew). The range's images are amd64-only, so none of
those boards can run on the only phēnix rig here, the Apple Silicon Lima VM `phenix` (arm64,
16 vCPU, 48 GiB). The user wants arm64 images so the boards can run here, and the work posted
back to GhostofGoes: a PR to brew with the arm64 builds, and the run results on burger PR #38.

Success: `./burger run brew-ci --route brew-ci-arm64` on the Lima rig brings up the 5-VM ci
range from arm64 images, and its health items (`bennu/brew-cellar`, `bennu/brew-polled`) report
real results (pass, or a fail that points at a range or item problem, not at the port).

## Goals

1. A PR to GhostofGoes/brew that builds arm64 versions of the four ci images (cm-sim, cm-otsim,
   cm-openplc, cm-fuxa) from the existing configs in `images/`, without duplicating them.
2. A `brew-ci-arm64` route for burger, posted on PR #38 as a suggested change (not pushed to the
   PR author's branch), plus a comment with the run results.

## Non-goals

- lite (37 VMs, about 69 GB) and full (44 VMs, about 160 GB): they do not fit the 48 GiB Lima VM.
  lite is a possible follow-up (needs the VM grown and an arm64 VyOS); not in this work.
- CI publishing of arm64 images in brew's Images workflow (GitHub arm64 runners exist). Mention it
  as a follow-up in the brew PR; don't build it.
- Changing the amd64 builds or any existing brew config.

## Anti-goals

- Hand-maintained `cm-*-arm64.yml` copies of each config (they drift).
- Anything that changes what an amd64 build produces.

## Constraints and facts (from recon)

- brew's image configs are phēnix `Image` configs in `images/<name>.yml` (moved from
  `topology/phenix-images/` in brew commit cc90657, 2026-11-29). They are noble, minbase,
  `us.archive.ubuntu.com` mirror, `linux-image-generic` (arch-neutral package name), and build
  with `phenix image build -o <dir> -c -x <name>`, then `phenix image inject-miniexe
  /usr/local/bin/miniccc <dir>/<name>.qc2`.
- Arch-specific content in the four ci configs:
  - cm-sim: two apt sources with `Architectures: amd64` (OpenSearch, Grafana; both publish arm64).
  - cm-fuxa: Node 22.14.0 tarball `node-v22.14.0-linux-x64.tar.xz` with a pinned sha256, and one
    `Architectures: amd64` apt source (Wazuh agent; publishes arm64).
  - cm-otsim and cm-openplc build from source (ot-sim, OpenPLC); HELICS 3.6.1 is installed from
    PyPI, which has `manylinux_2_28_aarch64` wheels.
- The proven arm64 image path on this rig is phenix-waterway-range `images/build.sh`:
  `phenix image create`/`--dry-run` to get the `.vmdb`, then `uefi_patch.py` rewrites msdos +
  grub-bios into GPT + ESP + grub-uefi (root becomes partition 2), the mirror is
  `ports.ubuntu.com/ubuntu-ports`, and arm64 `miniccc` (from the minimega container,
  `/opt/minimega/bin/miniccc`) is injected into partition 2. Builds run natively (arm64 container
  on arm64), so no qemu-user.
- burger: an arm64 route is one with an `image_map`; `arm64_node()` gives a node the arm64
  hardware block (cpu host, virtio drives, `inject_partition: 2`, machine virt, AAVMF firmware,
  xhci). Today it is applied only to nodes burger injects, never to the base topology's nodes,
  which on the waterway-arm64 route already carry that block. brew's topology nodes are amd64
  (`inject_partition: 1`, no machine/firmware).
- The range also needs its `cherrymountain` phēnix app in the rig's phēnix container.
  `apps/Dockerfile` is a `--no-deps` pip install of pure Python on top of a phēnix image, so it
  layers onto the rig's arm64 phēnix image with `--build-arg PHENIX_IMAGE=<rig image>`. Only the
  white-cell tooling (plantevent, autotunnel) needs brew's phēnix fork; the ci health items do not.
- The app finds the management NIC by whatever name the guest gives it, so arm64 kernel NIC names
  (eth0, ...) should not matter.

## Approaches (picked: A)

- **A. Converter script in brew (picked).** One script derives an arm64 build from each existing
  `images/<name>.yml`: arm64 mirror, arm64 apt architectures, per-image arch substitutions (the
  Node tarball and its sha), UEFI vmdb patch, arm64 miniccc into partition 2. One copy of each
  config; amd64 untouched. Reuses the waterway method.
- B. `cm-*-arm64.yml` files beside the originals: easiest to read, but every config twice and they
  drift (anti-goal).
- C. Recipes in the user's phenix-waterway-range repo wrapping brew's install scripts: nothing for
  GhostofGoes to merge, so it misses goal 1.

## Design

### brew: `tools/arm64/` (the PR)

- `tools/arm64/arm64_image.py` (Python, stdlib + PyYAML, which brew's tools already use; check):
  - `convert <images/name.yml> <out.yml>`: writes an arm64 Image config named `<name>-arm64`.
    Rules, all applied to the YAML text of the config:
    - `mirror: http://us.archive.ubuntu.com/ubuntu/` -> `http://ports.ubuntu.com/ubuntu-ports/`
    - `Architectures: amd64` -> `Architectures: arm64`
    - per-image table (in the script): cm-fuxa `node-v$NODE_VERSION-linux-x64.tar.xz` ->
      `-linux-arm64.tar.xz` and its `NODE_SHA256` value -> the arm64 sha256 from the same
      SHASUMS256.txt (look it up once, pin it in the table with the URL in a comment).
    - Guard: after the rules, fail if `amd64`, `x86_64`, `x64` or `i386` still appears outside an
      allowlist, naming the image and line, so a new arch-specific line in a config breaks the
      arm64 build loudly instead of building a broken image.
  - `uefi <file.vmdb>`: the waterway `uefi_patch.py` rewrite (msdos -> GPT + ESP, grub bios ->
    uefi), idempotent, with its self-test. Port it (it is the user's own code; keep its tests).
- `tools/arm64/build.sh <name> <out dir>`: runs on the phēnix host (decided: no Lima wrappers
  in brew; this rig drives it through `limactl shell phenix`). `PHENIX` (default
  `docker exec phenix phenix`) is the phēnix command and `MINICCC` (default: copied out of the
  `minimega` container's `/opt/minimega/bin/miniccc`) the arm64 miniccc. Steps: convert,
  `phenix config create`, `phenix image build --dry-run -o <dir> <name>-arm64` to write the
  vmdb, `arm64_image.py uefi`, `phenix image build -c -x -o <dir> <name>-arm64` (after the vmdb
  patch: the build must use the patched vmdb, see the waterway build.sh for how it passes it),
  then `phenix image inject-miniexe <miniccc> <dir>/<name>-arm64.qc2:2`.
- `images/README.md`: a short "arm64" section: what it builds, the command, that it is tested
  only for the four ci images on an Apple Silicon Lima rig, and that publishing arm64 images
  from the Images workflow is future work.
- Tests: the converter's rules and guard and the uefi patch, as a pytest file under brew's
  existing test layout (tools/ci/tests suggests pytest; follow what is there). They run offline.

### burger: `brew-ci-arm64` route (suggested change on PR #38)

- `routes/brew-ci-arm64.yaml`: as `brew-ci`, with `images:` naming the four `-arm64` files (so
  `preflight --route` checks them), `image_map` (cm-sim.qc2 -> cm-sim-arm64.qc2, and the other
  three), and a new field `arm64_base: true`. brew-ci's nodes carry no `advanced`, `overrides`
  or `cpu` that `arm64_node()` would overwrite.
- `arm64_base` (new, in `routes.py` `_FIELDS` and `Route`): render applies `arm64_node()` to every
  base topology node too, mapping its images. Explicit opt-in, so the waterway-arm64 routes,
  whose base nodes are already arm64, are unchanged. Error if set without `image_map`.
- Health items `bennu/brew-cellar` and `bennu/brew-polled`: add `brew-ci-arm64` to `routes`.
- A golden test for the route, as PR #38 does for `brew-ci`.

### Rig setup (not code; for the run)

1. Clone brew into the path the rig's phēnix container sees as
   `/phenix/topologies/cherrymountain-brewery` (git lfs pull), and build the four images with
   `tools/arm64/build.sh` into `/phenix/images`.
2. Install the cherrymountain app into the running phēnix container (decided):
   `docker exec phenix python3 -m pip install --break-system-packages --no-deps
   --no-build-isolation <brew>/apps`, as burger's `install` does for phenix-apps. The rig runs
   stock `phenix:arm64`, and a board without a `phenix:` key does not recreate the container, so
   the install survives `burger run`; a container recreate drops it, so repeat this step then.
3. `./burger run brew-ci --route brew-ci-arm64 --linux-only` from the Mac checkout via
   `limactl shell phenix` with `BURGER_VENV=.venv-lima` (the rig's run rule), one board at a
   time; `burger down` it afterwards.

## Order and checkpoints

1. Spike first (throwaway): convert + build cm-sim only, boot it in an isolated 1-VM phēnix
   experiment, confirm it boots, miniccc checks in, and its services start. This is where the
   unknowns are (UEFI patch on brew's vmdb, packages on ports, HELICS wheel). Stop and report if
   it fails in a way the converter cannot fix.
2. Converter + tests in a brew fork branch; build all four.
3. burger route + golden test on a branch of PR #38's head.
4. Rig run; collect the board report. Pass for this work (decided): the five VMs boot from the
   arm64 images, register with cc, and both health items return results. A fail caused by the
   port is fixed in the brew PR; a fail in a range config or a burger item is reported to
   GhostofGoes (on PR #38 or a brew issue), not fixed here, and does not block posting.
5. Post: brew PR (fork `adamsrnmsu/brew`, created then), and on burger PR #38 a comment with the
   results and a link to a branch `brew-ci-arm64` in adamsrnmsu/everything-burger based on #38's
   head (decided), for GhostofGoes to pick up. Pushing, forking and posting each wait for the
   user's yes.

## Left to the builder

- Exact allowlist for the guard; how the per-image table is laid out.
- Whether the build script lives as `.sh` or a subcommand of the Python tool.
- Test file names and fixtures.
- Golden-file mechanics in burger (follow `scripts/regen_goldens.py`).

## Risks

- brew's vmdb may differ from waterway's in partition steps; `uefi` must fail loudly (it does:
  pattern-not-found exits) and the spike catches it.
- Something in cm-otsim or cm-openplc's source builds may assume x86 (OpenPLC's install.sh
  plugins). The image configs already check required build outputs, so the build fails rather
  than producing a broken image.
- PR #38 may change (it is a draft); the suggested change targets its head at posting time.
