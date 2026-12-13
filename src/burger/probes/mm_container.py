"""mm-container: one minimega container with cgroup v2 limits (minimega #1786) against the
live minimega, from the minimega container.

On a cgroup v2 host a minimega without #1786 exits FATAL on `vm launch container`, Docker
restarts it, and every VM in every experiment dies. So the probe reads the cgroup state first
and launches nothing unless the new entrypoint set it up: the controllers `cpu` and `memory`
are on in the cgroup of the minimega container, which cgroup v2 only allows once the processes
have moved to a child cgroup. The binary must also hold the log text of #1786, because a
minimega container on the host cgroup namespace shows the host cgroup, where the controllers are on.

The container is made in its own namespace, from the root file system of an image already on
the host (the minimega image by default, or BURGER_MMCTR_IMAGE), unpacked under the minimega
files directory. The namespace, the VM and the files are removed in a `finally`."""

import csv
import io
import os
import time

from burger.checks import Row
from burger.config import BurgerError

ITEM = "mm-container"
PREFIX = "burger-mmctr-"
MEMORY = 128  # MB, as `vm config memory`
VCPUS = 1
LIMITS = {"memory.max": str(MEMORY * 1024 * 1024), "cpu.max": f"{VCPUS * 1000000} 1000000"}

# Run in the minimega container. Prints `ok <cgroup dir>` or `no: <reason>`; never launches.
GUARD = r"""
b=${MM_BASE:-/tmp/minimega}
p=$(cat "$b/minimega.pid") || { echo "no: cannot read $b/minimega.pid"; exit 0; }
d=$(tr '\0' '\n' < "/proc/$p/cmdline" | sed -n 's/^-cgroup=//p')
[ -n "$d" ] || { echo "no: minimega has no -cgroup flag"; exit 0; }
grep -aq 'is delegated to minimega' "/proc/$p/exe" ||
  { echo "no: this minimega binary predates #1786"; exit 0; }
[ -f "$d/cgroup.controllers" ] || { echo "no: $d is not cgroup v2"; exit 0; }
for c in cpu memory; do
  grep -qw "$c" "$d/cgroup.subtree_control" ||
    { echo "no: $d does not give $c to its children (minimega predates #1786)"; exit 0; }
done
echo "ok $d"
"""


def cgroup_dir(host, s) -> str:
    """The cgroup directory minimega puts containers under, or raise why it is not safe."""
    res = host.run(["docker", "exec", s.mm_ctr, "sh", "-c", GUARD], check=False, capture=True)
    out = (res.stdout or "").strip().splitlines()[-1:] or [""]
    if res.returncode or not out[0].startswith(("ok ", "no: ")):
        why = (res.stderr or res.stdout or f"exit {res.returncode}").strip()
        raise Unsafe(f"cannot read the cgroup state: {why[-200:]}")
    if out[0].startswith("no: "):
        raise Unsafe(out[0][4:])
    return out[0][3:]


def out(res, cmd, check=True) -> str:
    if check and res.returncode:
        raise BurgerError(f"{' '.join(cmd)}: {(res.stderr or res.stdout).strip()}")
    return res.stdout or ""


class Unsafe(Exception):
    """A launch could make minimega exit; the probe is skipped."""


class Probe:
    def __init__(self, host, s, cgroup: str):
        self.host, self.s, self.cgroup = host, s, cgroup
        self.tag = f"{os.getpid()}-{int(time.time())}"
        self.ns = self.vm = f"{PREFIX}{self.tag}"
        self.dir = self.cid = ""
        self.vmid = ""
        self.before: set[str] = set()

    def mm(self, *cmd):
        return out(self.host.mm(self.ns, *cmd), cmd)

    def sh(self, *cmd, check=True) -> str:
        """A command on the host; stdout, or an error unless check is False."""
        return out(self.host.run(cmd, check=False, capture=True), cmd, check)

    def ctr(self, *cmd, check=True) -> str:
        return self.sh("docker", "exec", self.s.mm_ctr, *cmd, check=check)

    def info(self) -> dict:
        out = self.mm(".csv true .headers true .annotate false .columns id,state,type vm info")
        rows = list(csv.DictReader(io.StringIO(out)))
        if not rows:
            raise BurgerError("vm info lists no VM")
        return rows[0]

    def until(self, what: str, ok):
        """Poll for up to BURGER_MMCTR_SECONDS (default 20); raise with the last value."""
        end, got = time.time() + int(os.environ.get("BURGER_MMCTR_SECONDS", "20")), None
        while True:
            try:
                got = ok()
            except BurgerError as e:
                got = str(e)
            else:
                if got is True:
                    return
            if time.time() >= end:
                raise BurgerError(f"{what}: {got}")
            time.sleep(1)

    def cg(self, name: str) -> str:
        return self.ctr("cat", f"{self.cgroup}/minimega/{self.vmid}/{name}").strip()

    def netns(self) -> set[str]:
        out = self.ctr("ls", "/var/run/netns", check=False)
        return {n for n in out.split() if n.startswith("meganet_")}

    def setup(self):
        """Unpack the root file system and launch; the VM is running after this."""
        shown = self.sh("docker", "inspect", "-f", "{{.Config.Image}}", self.s.mm_ctr, check=False)
        image = os.environ.get("BURGER_MMCTR_IMAGE") or shown.strip()
        if not image:
            raise BurgerError(f"no image for {self.s.mm_ctr}: set BURGER_MMCTR_IMAGE")
        base = self.ctr("printenv", "MM_FILEPATH", check=False).strip() or "/tmp/minimega/files"
        self.dir = f"{base}/{self.ns}"
        self.ctr("mkdir", "-p", self.dir)
        self.cid = self.sh("docker", "create", image, "/bin/sleep").strip()
        self.sh(
            "sh",
            "-c",
            f"docker export {self.cid} | docker exec -i {self.s.mm_ctr} tar -x -C {self.dir}",
        )
        self.before = self.netns()
        for line in (
            f"vm config filesystem {self.dir}",
            "vm config init /bin/sleep 900",
            f"vm config memory {MEMORY}",
            f"vm config vcpus {VCPUS}",
            f"vm launch container {self.vm}",
            f"vm start {self.vm}",
        ):
            self.mm(line)

    # each step returns the reason it passed with, or raises
    def launch(self):
        self.setup()

        def now():
            i = self.info()
            self.vmid = i["id"]
            return (i["state"], i["type"]) == ("RUNNING", "container") or str(i)

        self.until("not RUNNING as a container", now)
        return f"RUNNING, container, id {self.vmid}"

    def limit(self, name: str):
        got = self.cg(name)
        if got != LIMITS[name]:
            raise BurgerError(f"{name} is '{got}', not '{LIMITS[name]}'")
        return f"{name} is {got}"

    def toggle(self, verb: str, freeze: str, state: str):
        self.mm(f"vm {verb} {self.vm}")

        def now():
            got = (self.cg("cgroup.freeze"), self.info()["state"])
            return got == (freeze, state) or f"cgroup.freeze and state are {got}"

        self.until(f"vm {verb}", now)
        return f"cgroup.freeze {freeze}, {state}"

    def gone(self):
        """After kill, flush and clear namespace: no cgroup directory and no new netns link."""
        self.drop()
        left = self.ctr("ls", f"{self.cgroup}/minimega", check=False).split()
        new = self.netns() - self.before
        if self.vmid in left or new:
            raise BurgerError(f"cgroup dirs {left}, new netns links {sorted(new)}")
        return "no cgroup directory, no meganet link"

    def drop(self):
        """Kill the VM and remove the namespace; errors mean it is already gone."""
        for cmd in (f"vm kill {self.vm}", "vm flush"):
            self.host.mm(self.ns, cmd)
        self.host.mmg("clear namespace", self.ns)

    def clean(self):
        self.drop()
        if self.dir:
            self.ctr("rm", "-rf", self.dir, check=False)
        if self.cid:
            self.sh("docker", "rm", "-f", self.cid, check=False)

    def run(self) -> list[Row]:
        steps = {
            "launch": self.launch,
            "memory.max": lambda: self.limit("memory.max"),
            "cpu.max": lambda: self.limit("cpu.max"),
            "stop freezes": lambda: self.toggle("stop", "1", "PAUSED"),
            "start thaws": lambda: self.toggle("start", "0", "RUNNING"),
            "kill cleans up": self.gone,
        }
        rows = []
        try:
            for check, step in steps.items():
                try:
                    rows.append(Row(ITEM, check, "ok", step(), []))
                except (
                    Exception
                ) as e:  # the steps depend on each other: the first failure ends them
                    rows.append(Row(ITEM, check, "FAIL", f"{type(e).__name__}: {e}", []))
                    break
        finally:
            self.clean()
        return rows


def run(host, s, res, man) -> list[Row]:
    if not s.mm_ctr:
        return [Row(ITEM, "probe", "skipped", "needs BURGER_MINIMEGA_CONTAINER", [])]
    try:
        cgroup = cgroup_dir(host, s)
    except Unsafe as e:
        return [Row(ITEM, "probe", "skipped", str(e), [])]
    return Probe(host, s, cgroup).run()
