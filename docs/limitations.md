# Limitations and troubleshooting

- soap runs without `ignition`, `netmonitor` and `attacker` (the soap route's
  `drop_nodes`), so only `bennu.qc2` is needed; an item can keep one with
  `requires.keep_nodes`. Without Ignition nothing polls DNP3 on the RTUs, so a
  traffic check on soap would see nothing. soap's `mirror` app goes with
  `netmonitor`.
- The `bench` switchboard measures the field device binary on a real RTU VM, but
  its provider is a REP responder inside that VM, not the route's provider: the
  real ones reject invented tags (PyPower answers ERR, which makes the device
  retry point by point) and the Simulink provider's FIFO overflows at about 256
  tag writes per solver step. The number is the field device's write cost, not a
  provider round trip. It needs `python3` with `zmq` on the RTU (`bennu.qc2` has
  both). A cycle slower than the window (a pre-#55 build, about 400 s) fails as
  "fewer than 2 cycles"; to time stock `bennu.qc2`, drop the `bennu:` block.
- The `opendss` switchboard does not run OpenDSS through the apps or the provider:
  the apps' `Simulator` enum has no OpenDSS and soap runs PyPower. The
  `opendss-batched-write` item builds the solver in-process on the provider VM
  with its sockets stubbed out, so the provider REP socket is not exercised. It
  needs `opendssdirect` on the VM; the pybennu wheel installs with `--no-deps`, so
  without it the row is WARN, not pass. To see the bug, drop the `bennu:` block
  (stock `bennu.qc2`): the row FAILs naming the load that did not change.
- The `ssh` switchboard reaches rtu-1 through `mgmt_tap`'s tap on the host, so it
  only works when the phēnix container shares the host's network.
- The `brew-*` switchboards (the CherryMountain Brewery) have not run on a phēnix host.
  Their checks are the range's own state-of-health expectations turned into cc
  commands, so a wrong expectation there is wrong here too. burger does not apply the
  range's workflow file: no pinned VLAN ids, the experiment and its mirror are on
  phēnix's default bridge, not the range's own, and only `${BRANCH_NAME}` is filled in
  ([routes](routes.md#workflow-directory-routes)). The scenario's ntp, vrouter and soh
  apps are phēnix core: they come from the range's phēnix image, not from the apps
  under test, and no item checks time sync. burger injects no `miniccc` on these
  routes; every check relies on the one the range's images carry. The VyOS routers and
  firewalls have no check of their own (`brew-conduits` tests what they pass and
  drop), and burger's minirouter interface workaround skips them. The full variant's
  own SCORCH pipeline (a vendor session, PLC re-upload, Wazuh and Malcolm detections)
  does not run. `brew-plant` and `brew-conduits` put several things in one command per
  host, and several hosts can share a command: when it fails on one, each of their rows
  is `skipped: health failed on one of <hosts>` and the run's status row is the FAIL.
  The attempt log has the host and what it lacks.

- burger works around these rig, image and upstream problems:
  - On the rig tested, bennu VMs never registered with cc: no `miniccc` binary
    at `/opt/minimega/bin/miniccc` and no `virtio_console` loaded. That is
    likely an image built without `phenix image inject-miniexe`, not a defect
    in `bennu.qc2` itself. `up` injects the minimega container's own `miniccc`
    either way, so the agent always matches the server.
  - The vrouter app reports success when the minirouter CLI cannot reach its
    control socket, leaving router interfaces down. Once the VMs run, `up`
    re-sends each router's interface addresses over cc (busybox-safe `ip addr
    add`, UUIDs from minimega's `vm info`). Reported as
    [sceptre-phenix-images#42](https://github.com/sandialabs/sceptre-phenix-images/issues/42).
- Behind a TLS-intercepting proxy, give burger a [site file](proxy.md): it
  carries the site CA, proxy and mirrors into every docker step, including
  `bennu-check`.
- SCORCH templating eats `${...}` in cc commands and validators; keep it out of
  any `cc` component, including the ones in `components/*.yaml`.

- The `fifo` boards (`fifo` on x86 waterway, `fifo-arm` and `fifo-no66` on arm64) only
  mean something on waterway's C++ simulink provider; `fifo-no66` is meant to fail. The sender needs `bennu-probe` on
  the RTU (it ships in the bennu deb). The reply text is whatever the probe
  prints: the pass/fail comes from its exit code (0 only on `ACK`). The solver
  silently skips unknown tag names unless built with DEBUG.
- Written against phēnix and minimega source; the first live run is its real test.
- A minimega board (`minimega:` or `--minimega`) builds only pushed refs: a PR, or
  a branch on the fork or upstream. A local checkout that is not pushed cannot
  be used, unless `BURGER_MINIMEGA_REPO` points at a clone on the phēnix host
  that has the ref. The build runs in a git worktree, whose `.git` is a file, so
  `minimega -e version` in the built image may show no commit; `verify` reads the
  commit from the container's `burger.minimega` label instead. phēnix itself is
  not rebuilt for a minimega board: its Go binary does not import the minimega repo
  (a `phenix:` board builds its own, see the run book).
- `./burger update --only containers` on a host whose minimega a board swapped
  recreates the stock minimega container and then copies its `minimega.py` into
  phēnix, as `./burger down <switchboard>` does. If compose does not recreate
  the container (a locally built service), both stay swapped until `down`.
- `--linux-only` drops SCADA, OPC, HMI and historian, so nothing polls the RTUs
  and the Modbus and mirror checks are skipped.
- `--linux-only` in `harden` still adds the monitor VM and mirror app, but
  with no SCADA traffic its tcpdump captures nothing, so those checks are skipped.
- The erspan advisory run adds an ERSPAN port to the host's `phenix` OVS bridge
  until its cleanup stage runs.

## Troubleshooting

- **`ModuleNotFoundError: No module named 'burger'` on a Mac.** macOS can mark the
  venv's `.pth` files hidden, and Python then skips them. Run
  `chflags nohidden .venv/lib/python3*/site-packages/*.pth`. The phēnix host
  (Linux) is not affected.
- **A switchboard fails before anything is built.** That is on purpose: unknown
  items, an item on a route it does not support, a missing PR an item needs,
  unset environment variables, and typos in item or switchboard fields are all
  reported at once, naming the file and field. `./burger check <switchboard>`
  shows the same errors offline.
- **`run` stopped and left the experiment up.** `run` stops at the first failing
  step so you can debug; `./burger down <switchboard>` removes it. The report
  is in `work/<switchboard>/report.md` and the log in
  `work/<switchboard>/burger.log`.
- **phēnix runs upstream apps again after a restart.** The phēnix container
  reinstalls upstream phenix-apps on every boot: re-run
  `./burger install <switchboard>` (`verify` flags the mismatch).
