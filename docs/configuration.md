# Configuration

| Variable | Default | Meaning |
|---|---|---|
| `BURGER_PHENIX_CONTAINER` | `phenix` | container running phēnix; empty for a native install. A board with its own phēnix swaps this container's image and needs it set |
| `BURGER_API` | `http://localhost:3000/api/v1` | phēnix REST API |
| `BURGER_TOKEN` | unset | JWT, when phēnix auth is on |
| `BURGER_WORK` | `work/` in the checkout | clones, worktrees, builds, results |
| `BURGER_APPS_REPO`, `BURGER_BENNU_REPO`, `BURGER_TOPOLOGIES_REPO`, `BURGER_MINIMEGA_REPO`, `BURGER_PHENIX_REPO` | `work/repos/*` | use an existing clone; burger only adds `refs/burger/*` and worktrees |
| `BURGER_TOPOLOGIES` | unset | topologies clone for `check` and the tests, so they need no `sync` |
| `BURGER_MINIMEGA_CONTAINER` | `minimega` | container burger copies `miniccc` from and sends router cc commands through; empty disables both. A board with its own minimega swaps this container's image and needs it set |
| `BURGER_FORK_OWNER` | the `gh` user | owner of the fork that `remote: fork` branches come from. Set it for a public fork and `gh` is not needed |
| `BURGER_PHENIX_DIR` | `/phenix` | phēnix's base directory (images, configs, SCORCH output) |
| `BURGER_IMAGES_DIR` | `$BURGER_PHENIX_DIR/burger/images` | `burger update --only bennu`: the sceptre-phenix-images checkout. It must be one directory that the host and the phēnix container both see at the same path, because the images Makefile hands paths to `docker exec` |
| `BURGER_SITE_TOPOLOGY`, `BURGER_SITE_SCENARIO` | unset | your topology and scenario, for the `site` route |
| `BURGER_SITE_PROVIDER` | `power-provider` | provider VM hostname on the `site` route |
| `BURGER_BREW` | `/phenix/topologies/cherrymountain-brewery` | the CherryMountain Brewery range's workflow directory (GhostofGoes/brew), for the `brew-*` routes: the directory that holds `phenix-configs/`, which burger reads, and `phenix-injects/`, which it copies. In a clone that is the repo root, or `topology/` once the range keeps them there. See [the run book](run-book.md#the-cherrymountain-brewery-routes) |
| `BURGER_RTDS_*` | see [the site route](run-book.md#the-site-route-your-own-rig) | `ES_VERIFY`, `ES_SERVER`, `ES_INDEX`, `RSCAD`, `RSCAD_URL`: values the rtds items read |
| `BURGER_SITE_CONFIG` | `~/.config/burger/site.yaml` if it exists | the [site file](proxy.md): proxy, CA certificates and mirrors for docker steps and git |
| `BURGER_BENCH_TAGS`, `BURGER_BENCH_CYCLE_MS`, `BURGER_BENCH_SECS`, `BURGER_BENCH_MAX_CYCLE_S` | `800`, `100`, `20`, `2.0` | the `bench` switchboard: output tags, field-device scan cycle (ms), measuring window (s) and the pass limit (s per write cycle) |
| `BURGER_MMCAP_SECONDS` | `10` | the `mm-capture` probe: seconds each capture runs before it is stopped and read back |
| `BURGER_VM_PASSWORD` | unset | root password of the `bennu.qc2` image, for the `ssh` switchboard only. It ends up in the rendered `scenario.json`, so keep it a lab-only value |

Fixed: upstream repos are `sandialabs/*`, PRs merge onto `main`, and the
topologies (waterway, soap, mitm) come from the topologies repo's `main`.
