import datetime as dt
import json
import os
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from loguru import logger

from burger import capture, minimega, phenix
from burger.bennu import bennu_startup, build_bennu
from burger.checks.status import collect_status, evaluate
from burger.compose import compose
from burger.config import BurgerError, Settings
from burger.iperf import build_iperf
from burger.render import DEBS_STARTUP, MINICCC_STARTUP, PROTONUKE_STARTUP, render
from burger.site import site_image
from burger.switchboard import Resolved, service_script
from burger.ui import spinner
from burger.vcs import board_dir, load_manifest


def _built_key(man: dict) -> dict:
    key = {"apps": man["apps"]["head"], "bennu": (man.get("bennu") or {}).get("sha")}
    if mm := man.get("minimega"):  # only then, so boards built before this stay built
        key["minimega"] = mm.get("image") or mm["sha"]  # the image says layered or not
    if px := man.get("phenix"):
        key["phenix"] = px.get("image") or px["sha"]
    return key


def _require_built(res: Resolved, settings: Settings, man: dict) -> Path:
    out = board_dir(settings, res.board.name) / "out"
    marker = out / "built.json"
    built = json.loads(marker.read_text()) if marker.is_file() else None
    if built != _built_key(man):
        raise BurgerError(
            f"switchboard '{res.board.name}' build does not match its sync; "
            f"run burger build {res.board.name}"
        )
    return out


def _download_debs(host, out: Path, uid: str, packages) -> None:
    """The extra deb packages, downloaded into out/debs (jammy: phēnix's default image
    release, which bennu.qc2 is built on)."""
    if not packages:
        return
    debs = out / "debs"
    shutil.rmtree(debs, ignore_errors=True)
    debs.mkdir()
    apt_image = site_image(host, "ubuntu:22.04")
    host.run(
        [
            "docker", "run", "--rm", "-v", f"{debs}:/out", "-w", "/out", apt_image,
            "bash", "-ec",
            f"apt-get update -qq && apt-get download -q {shlex.join(packages)} && "
            f"chown {uid} /out/*.deb",
        ]
    )  # fmt: skip


def _stage_goart(res: Resolved, settings: Settings, out: Path) -> None:
    """goart is a prebuilt Atomic Red Team runner, not built here; drop the binary at
    assets/art/goart and burger stages it for the injection."""
    name = "goart-arm64" if res.route.arm64 else "goart"
    src = settings.root / "assets" / "art" / name
    if not src.is_file():
        raise BurgerError(
            f"requires.goart needs the goart binary at assets/art/{name} (not committed; "
            "scripts/build-goart.sh builds it, or add your Atomic Red Team goart there)"
        )
    shutil.copy2(src, out / "goart")


def _build_swaps(res: Resolved, host, rd: Path, man: dict) -> None:
    """The minimega and phēnix images of a board that runs its own, tags into the manifest."""
    if mm := man.get("minimega"):
        mm["image"] = minimega.build_image(
            host, rd / "minimega", mm["sha"], res.route.minimega_layer
        )
    if px := man.get("phenix"):
        px["image"] = phenix.build_image(
            host, rd / "phenix", px["sha"], (man.get("minimega") or {}).get("image"),
            res.route.phenix_sed,
        )  # fmt: skip


def build(res: Resolved, settings: Settings, host) -> None:
    name = res.board.name
    rd, man = board_dir(settings, name), load_manifest(settings, name)
    out = rd / "out"
    out.mkdir(exist_ok=True)
    uid = f"{os.getuid()}:{os.getgid()}"

    # Python apps: a clean tree of the merged commit, installed into phēnix later.
    with (out / "apps-python.tar").open("wb") as f:
        host.run(["git", "-C", rd / "apps", "archive", "HEAD", "src/python"], stdout=f)

    # Go mirror app: static binary.
    go_image = site_image(host, "golang:1.24")
    go_src = rd / "apps" / "src" / "go"
    go_cache = settings.work / "cache" / "go"  # packages and modules, shared by every board
    go_cache.mkdir(parents=True, exist_ok=True)  # else docker makes it, owned by root
    host.run(
        [
            "docker", "run", "--rm", "-u", uid,
            "-v", f"{go_src}:/src", "-v", f"{out}:/out", "-v", f"{go_cache}:/cache",
            "-w", "/src", "-e", "CGO_ENABLED=0", "-e", "GOCACHE=/cache/build",
            "-e", "GOPATH=/cache/path", "-e", "GOFLAGS=-buildvcs=false -modcacherw", go_image,
            "go", "build", "-o", "/out/phenix-app-mirror", "./cmd/phenix-app-mirror",
        ]
    )  # fmt: skip

    _download_debs(host, out, uid, res.requires.debs_packages)

    if res.requires.iperf_static:
        build_iperf(host, settings, res.requires.iperf_static, out, uid)

    if res.requires.goart_nodes:
        _stage_goart(res, settings, out)

    if man["bennu"]:
        spec = res.board.bennu or {}
        install = spec.get("install", ["deb"])
        build_bennu(
            host, rd / "bennu", out, man, install, spec.get("pip", []), res.route.arm64,
            spec.get("pip_env", {}),
        )  # fmt: skip
    _build_swaps(res, host, rd, man)
    (rd / "manifest.json").write_text(json.dumps(man, indent=2) + "\n")
    (out / "built.json").write_text(json.dumps(_built_key(man)))
    logger.info("switchboard '{}' built into {}", name, out)


def install(res: Resolved, settings: Settings, host) -> None:
    name = res.board.name
    man = load_manifest(settings, name)
    out = _require_built(res, settings, man)
    mm, mm_image = (man.get("minimega") or {}).get("sha"), (man.get("minimega") or {}).get("image")
    px = man.get("phenix") or {}
    # First, stock when the board has none: a recreated phēnix loses the apps and minimega.py
    # installed below, and a killed run may have left its swap behind.
    phenix.ensure(host, settings, px.get("sha"), px.get("image"))
    if not mm:  # first: put stock back if a killed run left its minimega swapped in
        minimega.ensure(host, settings, None)
    stage = f"/tmp/burger/{name}"
    host.ctr("rm", "-rf", stage)
    host.put(out / "apps-python.tar", f"{stage}/apps-python.tar")
    host.ctr("tar", "-xf", f"{stage}/apps-python.tar", "-C", stage)
    host.ctr(
        "python3", "-m", "pip", "install", "--quiet", "--break-system-packages", "--no-cache-dir",
        "--force-reinstall", "--no-deps", "--no-build-isolation", f"{stage}/src/python",
    )  # fmt: skip
    # --no-deps keeps the container's other packages alone; prove the deps are there.
    # --no-build-isolation: the container has setuptools but no route to an index.
    host.ctr("python3", "-c", "import phenix_apps.apps.scorch.app, phenix_apps.apps.sceptre")
    host.put(out / "phenix-app-mirror", "/usr/local/bin/phenix-app-mirror")
    host.ctr("chown", "0:0", "/usr/local/bin/phenix-app-mirror")  # docker cp keeps the host uid
    host.ctr("chmod", "0755", "/usr/local/bin/phenix-app-mirror")
    marker = json.dumps({"switchboard": name, "apps": man["apps"]["head"]})
    host.ctr("sh", "-c", f"echo {shlex.quote(marker)} > /tmp/burger/installed.json")
    where = f"container {settings.ctr}" if settings.ctr else "this host"
    logger.info(
        "installed apps {} (switchboard '{}') into {}", man["apps"]["head"][:10], name, where
    )
    if mm:
        minimega.ensure(host, settings, mm, mm_image)


def services(res: Resolved, settings: Settings, host, action: str) -> None:
    """Run rig/<name>.sh start|stop for each of the board's host services,
    with the board's experiment name in EXP."""
    for name in res.board.services:
        logger.info("service {}: {}", name, action)
        host.run(["env", f"EXP={res.board.exp}", "sh", service_script(settings, name), action])


def _stage_startup(res: Resolved, settings: Settings, host, man: dict, out: Path) -> None:
    """The startup scripts (and the container's miniccc) the VMs run, into the render output."""
    if man.get("bennu"):
        (out / "00-burger-bennu.sh").write_text(bennu_startup(man))
    if res.requires.debs_packages:
        (out / "02-burger-debs.sh").write_text(DEBS_STARTUP)
    if settings.mm_ctr:
        src = f"{settings.mm_ctr}:/opt/minimega/bin/miniccc"
        if host.run(["docker", "cp", src, out / "burger-miniccc"], check=False).returncode:
            raise BurgerError(
                f"cannot copy miniccc out of container '{settings.mm_ctr}'; set "
                "BURGER_MINIMEGA_CONTAINER to the minimega container ('' skips the"
                " miniccc injection)"
            )
        (out / "01-burger-miniccc.sh").write_text(MINICCC_STARTUP)
    if res.requires.protonuke_nodes:
        src = f"{settings.mm_ctr}:/opt/minimega/bin/protonuke"
        if (
            not settings.mm_ctr
            or host.run(["docker", "cp", src, out / "burger-protonuke"], check=False).returncode
        ):
            raise BurgerError(
                "requires.protonuke needs protonuke from the minimega container "
                "(BURGER_MINIMEGA_CONTAINER)"
            )
        (out / "03-burger-protonuke.sh").write_text(PROTONUKE_STARTUP)


def _stage_assets(res: Resolved, settings: Settings, out: Path) -> None:
    """Stage any item-declared asset files (e.g. the trafficgen generators) into the render
    output so host.put carries them to {stage_dir}/assets, where the {asset_dir} token in
    item config resolves."""
    assets = {a for i in res.items for a in i.assets}
    if assets:
        adir = out / "assets"
        adir.mkdir(exist_ok=True)
        for rel in sorted(assets):
            src = settings.root / rel
            if not src.is_file():
                raise BurgerError(f"item asset not found: {rel}")
            shutil.copy2(src, adir / Path(rel).name)


def up(res: Resolved, settings: Settings, host, timeout: int) -> None:
    name, exp = res.board.name, res.board.exp
    rd, man = board_dir(settings, name), load_manifest(settings, name)
    stage_dir = f"{settings.phenix_dir}/burger/{name}"
    out = _require_built(res, settings, man)
    # `burger down` put stock minimega back; a board with its own must not start on stock.
    # Before miniccc is copied out below, so the VMs get the swapped container's miniccc.
    px, mm = man.get("phenix") or {}, man.get("minimega") or {}
    phenix.ensure(host, settings, px.get("sha"), px.get("image"))
    minimega.ensure(host, settings, mm.get("sha"), mm.get("image"))
    _stage_startup(res, settings, host, man, out)
    topo_dir = rd / res.route.topology_dir if res.route.topology_dir else None
    topo, scen = render(res, man, topo_dir, stage_dir, settings)
    (out / "topology.json").write_text(json.dumps(topo, indent=2))
    (out / "scenario.json").write_text(json.dumps(scen, indent=2))
    (rd / "state.json").write_text(json.dumps({"linux_only": res.linux_only}))

    _stage_assets(res, settings, out)
    down(res, host)  # clears a previous experiment of this name; the services start fresh below
    warn_other_experiments(host, exp)
    services(res, settings, host, "start")
    if topo_dir:  # the site route's assets are already where its scenario says
        topo_name = res.route.topology_dir
        host.put(topo_dir, f"{settings.phenix_dir}/topologies/burger-{topo_name}")
    host.ctr("rm", "-rf", stage_dir)  # a previous run's leftovers would ride along with the put
    host.put(out, stage_dir)
    host.phenix("config", "create", f"{stage_dir}/topology.json", f"{stage_dir}/scenario.json")
    host.phenix("experiment", "create", exp, "-t", exp, "-s", exp)
    host.phenix("experiment", "start", exp)
    wait_running(host, exp, timeout)
    fix_routers(host, settings, exp, topo)
    logger.info("experiment {} is up; next: burger scorch {}", exp, name)


def _describe(e: dict) -> str:
    """One running experiment as `name (N VMs, M vCPUs)`; do-not-boot VMs are not counted."""
    vms = [v for v in e.get("vms") or [] if not v.get("dnb")]
    cpus = sum(v.get("cpus") or 0 for v in vms)
    return f"{e.get('name')} ({len(vms)} VMs, {cpus} vCPUs)"


def warn_other_experiments(host, exp: str) -> None:
    """Other experiments' VMs slow every guest boot on a shared rig: on the arm64 Lima rig a
    9-VM board took 111-145 s to reach miniccc beside one idle 9-VM experiment and 49-57 s
    alone (burger-ic4), past wait_for_cc's 300 s once failed runs piled up."""
    data = host.api("/experiments") or {}
    exps = data.get("experiments") if isinstance(data, dict) else data
    others = [_describe(e) for e in exps or [] if e.get("running") and e.get("name") != exp]
    if others:
        logger.warning(
            "other experiments running: {}; their VMs slow this board's boot and cc "
            "registration (burger down them if they are not needed)",
            ", ".join(others),
        )


def wait_running(host, exp: str, timeout: int) -> None:
    deadline = time.time() + timeout
    with spinner(logger.debug) as say:
        while True:
            bad = not_running(host, exp)
            if not bad:
                return
            if time.time() > deadline:
                raise BurgerError(f"{exp} not running after {timeout}s: {bad}")
            say("up {}: waiting for VMs: {}", exp, bad)
            time.sleep(10)


def _is_down(vm: dict) -> bool:
    return not vm.get("dnb") and (vm.get("state") or "").lower() != "running"


def not_running(host, exp: str) -> str:
    info = host.api(f"/experiments/{exp}")
    if not info:
        return "experiment not found"
    if not info.get("running"):
        return "experiment not running"
    vms = (host.api(f"/experiments/{exp}/vms") or {}).get("vms") or []
    if not vms:
        return "no VMs listed"
    return ", ".join(f"{v.get('name')}={v.get('state')}" for v in vms if _is_down(v))


def is_router(node: dict) -> bool:
    # Topologies mark routers inconsistently; the image name is what matches in practice.
    drives = (node.get("hardware") or {}).get("drives") or [{}]
    return (
        node.get("type") == "Router"
        or (node.get("hardware") or {}).get("os_type") == "minirouter"
        or "minirouter" in str(drives[0].get("image", ""))
    )


def vm_uuids(host, exp: str, want: set, timeout: int = 60) -> dict:
    """name -> uuid from minimega (phēnix's API has no uuid), retried until
    every wanted VM is listed or the timeout passes."""
    deadline = time.time() + timeout
    while True:
        out = host.mm(
            exp, ".csv true .headers false .annotate false .columns name,uuid vm info"
        ).stdout
        uuids = dict(ln.strip().split(",", 1) for ln in out.splitlines() if ln.count(",") == 1)
        if want <= set(uuids) or time.time() > deadline:
            return uuids
        time.sleep(5)


def fix_routers(host, settings: Settings, exp: str, topo: dict) -> None:
    """Re-deliver each router's interface config over cc. The vrouter app can
    report success while the minirouter CLI fails (control socket missing),
    leaving every interface down. cc queues per filter until the client
    registers; each command ends with a show, so its response proves the state."""
    if not settings.mm_ctr:
        return
    routers = [n for n in topo["spec"]["nodes"] if is_router(n)]
    if not routers:
        return
    uuids = vm_uuids(host, exp, {n["general"]["hostname"] for n in routers})
    for node in routers:
        name = node["general"]["hostname"]
        uuid = uuids.get(name)
        if not uuid:
            logger.warning(
                "router '{}': not in minimega's VM list; skipping its interface fix", name
            )
            continue
        if host.mm(exp, "cc", "filter", f"uuid={uuid}").returncode:
            logger.warning(
                "router '{}': minimega in '{}' unreachable; skipping its interface fix",
                name,
                settings.mm_ctr,
            )
            continue
        for i, iface in enumerate(node["network"]["interfaces"]):  # minimega attaches NICs in order
            if not iface.get("address"):
                continue
            # busybox ip: no `addr replace`; `add` of a present address errors harmlessly.
            cmd = (
                f"ip link set eth{i} up; "
                f"ip addr add {iface['address']}/{iface['mask']} dev eth{i} 2>&1; "
                f"echo 1 > /proc/sys/net/ipv4/ip_forward; "
                f"ip -4 addr show dev eth{i}"
            )
            host.mm(exp, "cc", "exec", "/bin/sh", "-c", f'"{cmd}"')  # quoted: one argument to sh -c
        host.mm(exp, "clear", "cc", "filter")
        logger.info("router '{}': interface config queued over cc (vrouter workaround)", name)


MM_CSV = ".csv true .headers false .annotate false .columns"


def _vm_states(host, exp) -> list[str]:
    """States of the VMs in minimega's namespace `exp`; [] when it isn't there. The list
    comes first because naming a namespace in a command creates it."""
    if exp not in host.mmg(MM_CSV, "namespace", "namespace").stdout.split():
        return []
    return host.mm(exp, MM_CSV, "state", "vm", "info").stdout.split()


def _clear(host, exp, tries: int) -> bool:
    for i in range(tries):
        if i:
            time.sleep(2)
        if not host.mmg("clear", "namespace", exp).returncode and not _vm_states(host, exp):
            return True
    return False


def verify_torn_down(host, exp: str, tries: int = 30) -> None:
    """Make sure minimega holds no VMs of `exp`; phēnix cannot be trusted to say so.

    `phenix exp stop` marks the experiment stopped (and `exp delete` then removes it) even
    when minimega's `clear namespace` failed, e.g. "scheduler still running for namespace"
    while a launch is in flight, leaving the VMs running. Retry the clear (the scheduler
    finishes), then kill and flush by hand; raise if VMs are still there."""
    vms = _vm_states(host, exp)
    if not vms:
        host.mmg("clear", "namespace", exp)  # an empty leftover namespace, or none (harmless error)
    elif not _clear(host, exp, tries):
        logger.warning(
            "{} VM(s) of '{}' survived phenix stop/delete in minimega ({}); killing them",
            len(vms),
            exp,
            ", ".join(sorted(set(vms))),
        )
        host.mm(exp, "vm", "kill", "all")
        host.mm(exp, "vm", "flush")
        if not _clear(host, exp, 1):
            raise BurgerError(f"minimega still holds VMs of '{exp}'; clear namespace {exp} failed")


def down(res: Resolved, host) -> None:
    exp = res.board.exp
    info = host.api(f"/experiments/{exp}")
    if info:
        if info.get("running"):
            try:
                host.phenix("experiment", "stop", exp)
            except BurgerError as e:  # phenix marked it stopped anyway; minimega is checked below
                logger.warning("phenix stop of '{}' failed: {}", exp, e)
        host.phenix("experiment", "delete", exp)
    host.phenix("config", "delete", f"scenario/{exp}", f"topology/{exp}", check=False, capture=True)
    verify_torn_down(host, exp)  # also when phenix forgot exp: an earlier down may have failed


def collect(res: Resolved, settings: Settings, host, i: int, since: str = "") -> dict:
    """Status files of run i, keyed by (component, stage); `since` drops older files."""
    dst = board_dir(settings, res.board.name) / "results" / f"run-{i}"
    src = f"{settings.phenix_dir}/images/{res.board.exp}/files/scorch/run-{i}"
    if not host.fetch(src, dst):
        return {}
    return collect_status(dst, since)


def cc_registered(host, exp: str) -> set:
    """UUIDs of the cc clients registered in the experiment's namespace."""
    out = host.mm(exp, ".csv true .headers false .annotate false .columns uuid cc clients").stdout
    return {ln.strip() for ln in out.splitlines() if ln.strip()}


def _cc_wanted(host, exp: str) -> set[str]:
    """The names of the VMs that run miniccc (not do-not-boot)."""
    vms = (host.api(f"/experiments/{exp}/vms") or {}).get("vms") or []
    return {v["name"] for v in vms if v.get("name") and not v.get("dnb")}


def wait_for_cc(host, settings: Settings, exp: str, timeout: int = 300, clock=time) -> None:
    """Block until every VM of the run has registered with cc, or the timeout passes.
    A cc command sent to a client that has not registered yet can be lost (once
    commands are not re-delivered), so health must not start before this."""
    if not settings.mm_ctr:
        return
    want = _cc_wanted(host, exp)
    if not want:
        return
    deadline = clock.time() + timeout
    with spinner(logger.debug) as say:
        while True:
            uuids = vm_uuids(host, exp, want, timeout=-1)  # one look, no retry of its own
            registered = cc_registered(host, exp)
            missing = sorted(n for n in want if uuids.get(n) not in registered)
            if not missing:
                return
            if clock.time() > deadline:
                logger.warning(
                    "cc clients not registered after {} s: {}", timeout, ", ".join(missing)
                )
                return
            say(
                "{}: waiting for cc clients ({} of {}): {}",
                exp, len(want) - len(missing), len(want), ", ".join(missing),
            )  # fmt: skip
            clock.sleep(5)


def _kill_scorch(host) -> None:
    """The timed-out docker exec leaves the scorch run going in the container."""
    host.ctr("pkill", "-f", "experiment scorch", check=False)
    host.ctr("pkill", "-f", "phenix-scorch-component-", check=False)


def _text(x) -> str:
    return x.decode(errors="replace") if isinstance(x, bytes) else x or ""


def _scorch_attempt(host, exp: str, i: int, first_cap: int, capped: bool):
    """One `phenix experiment scorch` of run i: (output, stderr, timed_out)."""
    try:
        res_run = host.phenix(
            "experiment", "scorch", exp, "-r", str(i), check=False, capture=True,
            **({"timeout": first_cap} if capped else {}),
        )  # fmt: skip
        return _text(res_run.stdout) + _text(res_run.stderr), _text(res_run.stderr), False
    except subprocess.TimeoutExpired as e:
        # routine on a slow boot: the settle loop retries, so not a warning
        logger.info(
            "run {} (health): first attempt still going after {} s; killing SCORCH", i, first_cap
        )
        _kill_scorch(host)
        return _text(e.stdout) + _text(e.stderr), "", True


# sceptre-phenix cmd/experiment_client.go: "... ended with %s status %q" when the CLI fails a run
_CLI_END = re.compile(r'ended with (\w+) status "((?:[^"\\]|\\.)*)"')


def _explains_cli(row) -> bool:
    return row[3] == "FAIL" or row[4].startswith("failed as expected")


def cli_end(output: str, stage_rows: list) -> tuple[str, bool] | None:
    """What the phenix CLI said of a run it failed, and whether the stage rows explain it:
    (detail, explained). None when the output has no failure end line. An empty status
    (sceptre-phenix#656) is never explained."""
    m = _CLI_END.search(output)
    if not m:
        return None
    explained = bool(m[2]) and any(map(_explains_cli, stage_rows))
    return f'CLI: {m[1]} status "{m[2]}"', explained


def _scorch_failed(
    res, settings, host, run: dict, i: int, since: str, judge, timed_out, cap, output=""
):
    """The FAIL rows of an attempt's results (one synthetic row for a timed-out first attempt,
    and one for a CLI failure the stage rows do not explain)."""
    if timed_out:
        return [("", "", "", "FAIL", f"first attempt exceeded {cap} s")]
    background, expect = judge
    rows = evaluate(run, collect(res, settings, host, i, since), background, expect)
    failed = [r for r in rows if r[3] == "FAIL"]
    end = cli_end(output, rows)
    if end and not end[1] and not failed:
        failed.append(("", "", "", "FAIL", end[0]))
    return failed


# How phenix-apps' SCORCH components log what they run on a VM, and a command's exit code.
_VM_CMD = re.compile(r"(?:executing command|receiving file) '(.*)' (?:in|from) VM ([\w.-]+)", re.S)
_EXIT = re.compile(r"exit code of '(-?\d+)'")


def _last_vm_command(docs: list) -> tuple[str, str] | None:
    """(VM, command) of the last command a stage's status-file logs show it running."""
    for line in reversed([ln for d in docs for ln in d.get("logs") or []]):
        if m := _VM_CMD.search(line):
            return m[2], " ".join(m[1].split())
    return None


def _describe_failure(row, results: dict) -> str:
    """A FAIL row traced back: its component/stage, detail, the VM and command its stage
    last ran, and that command's exit code, where the status files say."""
    _, comp, stage, _, detail = row
    docs = results.get((comp, stage), [])
    parts = [f"{comp}/{stage}: {detail}" if comp else detail]
    if found := _last_vm_command(docs):
        parts.append(f"VM {found[0]}: {found[1][:200]}")
    if codes := _EXIT.findall(
        "\n".join([detail, *(ln for d in docs for ln in d.get("logs") or [])])
    ):
        parts.append(f"exit code {codes[-1]}")
    return "; ".join(parts)


def _log_gave_up(health: bool, i: int, attempt: int, failed: list, log, why: str) -> None:
    if health:
        logger.warning("run {} (health) still failing at the --settle cap: {}", i, failed[0][4])
    # one line: the full SCORCH output is already in the attempt log
    logger.warning("run {} attempt {} failed: {} (output: {})", i, attempt, why, log)


def _write_attempt_log(res, settings, i: int, attempt: int, output: str):
    log = board_dir(settings, res.board.name) / "results" / f"run-{i}-attempt-{attempt}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text(output)
    return log


def _health_intro(host, settings, exp, i, settle, first_cap, clock) -> None:
    wait_for_cc(host, settings, exp, clock=clock)
    logger.info(
        "run {} (health): retrying until healthy, for at most {} s after the first "
        "attempt (--settle); the first attempt is capped at {} s",
        i,
        settle,
        first_cap,
    )


def _check_busy(exp: str, busy: int) -> None:
    if busy > 20:
        raise BurgerError(f"SCORCH on {exp} still busy after 10 min")


HEALTH_WAIT = 20  # seconds between two health attempts


def _scorch_run(res, settings, host, runs, i, judge, settle, clock, first_cap) -> None:
    """Run i of the scorch: health retries until healthy or --settle runs out."""
    exp, run = res.board.exp, runs[i]
    # Health waits on sceptre startup (field devices sleep 60 s, Windows
    # boots slowly), so retry it; every other run gets one shot.
    health = run.get("name") == "health"
    deadline = None  # set when the first attempt ends: VM boot time is not billed to --settle
    if health:
        _health_intro(host, settings, exp, i, settle, first_cap, clock)
    # verify reads the run's last attempt log: drop the ones an older scorch left
    for old in (board_dir(settings, res.board.name) / "results").glob(f"run-{i}-attempt-*.log"):
        old.unlink()
    busy = attempt = 0
    with spinner() as say:
        while True:
            since = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
            began = clock.time()
            say("run {} ({}) attempt {}: running SCORCH", i, run.get("name"), attempt + 1)
            # The first health attempt has no settle clock yet, so it gets its own cap.
            output, stderr, timed_out = _scorch_attempt(
                host, exp, i, first_cap, health and deadline is None
            )
            # A crashed attempt can still be winding down phēnix-side: wait it
            # out without spending the attempt (or the deadline) on it.
            if "already running" in stderr:
                busy += 1
                _check_busy(exp, busy)
                say("SCORCH is still finishing a previous run; retrying in 30 s")
                clock.sleep(30)
                continue
            attempt += 1
            log = _write_attempt_log(res, settings, i, attempt, output)
            failed = _scorch_failed(
                res, settings, host, run, i, since, judge, timed_out, first_cap, output
            )
            if not failed:
                logger.success("run {} ({}) passed on attempt {}", i, run.get("name"), attempt)
                return
            if deadline is None:
                deadline = clock.time() + settle * health  # only a health run has a settle window
            # Hard cap: retry only if another attempt like this one ends before the deadline.
            now = clock.time()
            length = now - began
            if now + HEALTH_WAIT + length > deadline:
                dst = board_dir(settings, res.board.name) / "results" / f"run-{i}"
                why = _describe_failure(failed[0], collect_status(dst, since))
                _log_gave_up(health, i, attempt, failed, log, why)
                return
            left = deadline - now  # >= HEALTH_WAIT here: the cap check above returned otherwise
            say(
                "run {} ({}) attempt {} not healthy yet: {}; settle {} s left, ~{} more "
                "attempt(s) fit; retrying in {} s (output: {})",
                i,
                run.get("name"),
                attempt,
                failed[0][4],
                int(left),
                int(left // (HEALTH_WAIT + length)),
                HEALTH_WAIT,
                log,
            )
            clock.sleep(HEALTH_WAIT)


def _with_captures(host, settings, res, runs, run, run_one) -> None:
    """Run each run (or only run), with the board's experiment captures from the end of the
    health run to the last run's, stopped also when a run raises."""
    started = None
    try:
        for i in range(len(runs)) if run is None else [run]:
            if started is None and runs[i].get("name") != "health":
                started = capture.start(host, settings, res)
            run_one(i)
    finally:
        if started:
            capture.stop(host, settings, res, started)


def scorch(
    res: Resolved,
    settings: Settings,
    host,
    run: int | None,
    settle: int,
    clock=time,
    first_cap: int = 600,
) -> None:
    name = res.board.name
    state_path = board_dir(settings, name) / "state.json"
    if not state_path.is_file():
        raise BurgerError(f"switchboard '{name}' is not up; run burger up {name}")
    if json.loads(state_path.read_text())["linux_only"] != res.linux_only:
        raise BurgerError(f"switchboard '{name}' was brought up with a different --linux-only")
    components, runs = compose(res, load_manifest(settings, name))
    background = {c["name"] for c in components if c.get("background")}
    expect = {i.name: i.expect_error for i in res.items if i.expect_error}
    if run is not None and not 0 <= run < len(runs):
        raise BurgerError(f"switchboard '{name}' has runs 0-{len(runs) - 1}")
    how = (background, expect)
    _with_captures(
        host, settings, res, runs, run,
        lambda i: _scorch_run(res, settings, host, runs, i, how, settle, clock, first_cap),
    )  # fmt: skip
    logger.success("scorch done; next: burger verify {}", name)
