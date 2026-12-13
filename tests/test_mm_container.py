import subprocess

import pytest

from burger import probes
from burger.probes import mm_container
from tests.conftest import res as resolved
from tests.fakes import FakeHost, enforce

CG = "/sys/fs/cgroup"
NS = "burger-mmctr-"
OK = f"ok {CG}"


def done(cmd, out="", rc=0, err=""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class FakeMM(FakeHost):
    """A minimega container in one namespace: a VM that moves through the launch, with the
    cgroup files minimega #1786 writes. Knobs break one thing each."""

    def __init__(self, settings, guard=OK, **knobs):
        super().__init__(None, settings)
        self.guard, self.state, self.frozen = guard, "", "0"
        self.launched = self.flushed = False
        self.knobs = {
            "memory": "134217728",
            "cpu": "1000000 1000000",
            "cg_left": False,
            "ns_left": False,
            "fail": (),
        } | knobs

    def netns(self):
        links = ["meganet_1"] + (
            ["meganet_9"] if self.launched or (self.flushed and self.knobs["ns_left"]) else []
        )
        return "\n".join(links) + "\n"

    def vm(self, cmd):
        if "vm launch" in cmd:
            if self.knobs.get("refuse"):
                return done(cmd, rc=1, err="Error (host): no")
            self.launched, self.state = True, "BUILDING"
        elif "vm start" in cmd:
            self.state, self.frozen = "RUNNING", "0"
        elif "vm stop" in cmd:
            self.state, self.frozen = "PAUSED", "1"
        elif "vm kill" in cmd:
            self.state = "QUIT"
        elif "vm flush" in cmd:
            self.launched, self.flushed = False, True
        elif ".csv true" in cmd:
            if not self.launched:
                return done(cmd, "id,state,type\n")
            return done(
                cmd, f"id,state,type\n7,{self.state},{self.knobs.get('type', 'container')}\n"
            )
        return done(cmd)

    def run(self, cmd, check=True, capture=False, **kw):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        line = " ".join(cmd)
        if any(line.startswith(f) for f in self.knobs["fail"]):
            return enforce(done(cmd, rc=1, err="boom"), cmd, check, capture)
        return enforce(self.answer(cmd, line), cmd, check, capture)

    def answer(self, cmd, line):
        k = self.knobs
        if "-e" in cmd and cmd[-1].startswith("clear namespace"):
            return done(cmd)
        if "-e" in cmd:
            return self.vm(line)
        if cmd[:3] == ["docker", "exec", "minimega"] and cmd[3] == "sh":
            return done(cmd, self.guard) if isinstance(self.guard, str) else self.guard(cmd)
        if cmd[:2] == ["docker", "inspect"]:
            return done(cmd, k.get("image", "minimega:master\n"))
        if cmd[:2] == ["docker", "create"]:
            return done(cmd, "cid1\n")
        if cmd[:3] == ["docker", "exec", "minimega"]:
            return self.inside(cmd, k)
        return done(cmd)

    def inside(self, cmd, k):
        what = cmd[3]
        if what == "printenv":
            return done(cmd, k.get("files", "/phenix/images\n"))
        if what == "ls" and cmd[4] == "/var/run/netns":
            return done(cmd, self.netns())
        if what == "ls":
            return done(cmd, "7\n" if self.launched or k["cg_left"] else "")
        if what == "cat":
            name = cmd[4].rsplit("/", 1)[1]
            return done(
                cmd,
                {"memory.max": k["memory"], "cpu.max": k["cpu"], "cgroup.freeze": self.frozen}[name]
                + "\n",
            )
        return done(cmd)


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(mm_container.time, "sleep", lambda s: None)
    monkeypatch.setenv("BURGER_MMCTR_SECONDS", "1")
    monkeypatch.delenv("BURGER_MMCTR_IMAGE", raising=False)


def go(host, settings):
    return mm_container.run(host, settings, resolved(settings, "main"), {})


def calls(host):
    return [" ".join(c) for c in host.calls]


def mm_cmds(host):
    return [c.split("-e ", 1)[1] for c in calls(host) if " -e " in c]


def test_probe_is_registered():
    assert probes.PROBES["mm-container"] is mm_container.run


def test_a_good_minimega_passes_every_step(settings):
    host = FakeMM(settings)
    rows = go(host, settings)
    assert [(r.item, r.check, r.verdict) for r in rows] == [
        ("mm-container", c, "ok")
        for c in (
            "launch",
            "memory.max",
            "cpu.max",
            "stop freezes",
            "start thaws",
            "kill cleans up",
        )
    ]
    assert [r.reason for r in rows] == [
        "RUNNING, container, id 7",
        "memory.max is 134217728",
        "cpu.max is 1000000 1000000",
        "cgroup.freeze 1, PAUSED",
        "cgroup.freeze 0, RUNNING",
        "no cgroup directory, no meganet link",
    ]


def test_it_makes_the_container_from_an_image_on_the_host(settings):
    host = FakeMM(settings)
    go(host, settings)
    got = calls(host)
    dirs = {c.split("filesystem ")[1].split()[0] for c in got if "vm config filesystem" in c}
    (d,) = dirs
    assert d.startswith(f"/phenix/images/{NS}")
    assert "docker inspect -f {{.Config.Image}} minimega" in got
    assert any(c.startswith("docker create minimega:master") for c in got)
    assert any(f"docker export cid1 | docker exec -i minimega tar -x -C {d}" in c for c in got)
    ns = f"namespace {d.rsplit('/', 1)[1]}"
    assert [m.split(ns + " ", 1)[1] for m in mm_cmds(host) if m.startswith(ns + " ")][:7] == [
        f"vm config filesystem {d}",
        "vm config init /bin/sleep 900",
        "vm config memory 128",
        "vm config vcpus 1",
        f"vm launch container {d.rsplit('/', 1)[1]}",
        f"vm start {d.rsplit('/', 1)[1]}",
        ".csv true .headers true .annotate false .columns id,state,type vm info",
    ]


def test_the_image_and_files_directory_can_be_set(settings, monkeypatch):
    monkeypatch.setenv("BURGER_MMCTR_IMAGE", "debian:arm64")
    host = FakeMM(settings, files="\n")
    go(host, settings)
    got = calls(host)
    assert any(c.startswith("docker create debian:arm64 ") for c in got)
    assert any("filesystem /tmp/minimega/files/" in c for c in got)


def test_no_image_is_a_launch_failure_with_the_cleanup_done(settings):
    host = FakeMM(settings, image="\n")
    (row,) = go(host, settings)
    assert (row.check, row.verdict) == ("launch", "FAIL")
    assert "BURGER_MMCTR_IMAGE" in row.reason
    assert not any("vm launch" in m for m in mm_cmds(host))


def test_it_cleans_up_the_namespace_the_files_and_the_rootfs(settings):
    host = FakeMM(settings)
    go(host, settings)
    got = calls(host)
    d = next(c.split("filesystem ")[1].split()[0] for c in got if "vm config filesystem" in c)
    ns = d.rsplit("/", 1)[1]
    assert f"docker exec minimega rm -rf {d}" in got
    assert "docker rm -f cid1" in got
    tail = mm_cmds(host)[-3:]
    assert tail == [
        f"namespace {ns} vm kill {ns}",
        f"namespace {ns} vm flush",
        f"clear namespace {ns}",
    ]


@pytest.mark.parametrize(
    "guard,why",
    [
        ("no: /sys/fs/cgroup does not give cpu to its children (minimega predates #1786)", "cpu"),
        ("no: /sys/fs/cgroup is not cgroup v2", "not cgroup v2"),
        ("", "cannot read the cgroup state"),
        ("garbage", "cannot read the cgroup state: garbage"),
        (lambda c: done(c, "ok /x", rc=1, err="boom"), "cannot read the cgroup state: boom"),
        (lambda c: done(c, "", rc=125), "cannot read the cgroup state: exit 125"),
    ],
)
def test_it_launches_nothing_when_the_cgroup_is_not_set_up(settings, guard, why):
    host = FakeMM(settings, guard=guard)
    (row,) = go(host, settings)
    assert (row.item, row.check, row.verdict) == ("mm-container", "probe", "skipped")
    assert why in row.reason
    assert not any(" -e " in c for c in calls(host))
    assert not any("docker create" in c or "mkdir" in c for c in calls(host))


def test_it_skips_without_a_minimega_container(settings):
    host = FakeMM(settings)
    (row,) = go(host, type(settings)(**{**settings.__dict__, "mm_ctr": ""}))
    assert (row.verdict, row.reason) == ("skipped", "needs BURGER_MINIMEGA_CONTAINER")
    assert host.calls == []


def test_it_reads_limits_below_the_directory_the_guard_named(settings):
    host = FakeMM(settings, guard="ok /sys/fs/cgroup/odd")
    go(host, settings)
    assert "docker exec minimega cat /sys/fs/cgroup/odd/minimega/7/memory.max" in calls(host)
    assert "docker exec minimega ls /sys/fs/cgroup/odd/minimega" in calls(host)


def test_a_wrong_limit_fails_that_step_and_ends_the_rest(settings):
    host = FakeMM(settings, memory="max")
    rows = go(host, settings)
    assert [(r.check, r.verdict) for r in rows] == [("launch", "ok"), ("memory.max", "FAIL")]
    assert rows[1].reason == "BurgerError: memory.max is 'max', not '134217728'"
    assert any("clear namespace" in m for m in mm_cmds(host))


def test_a_wrong_cpu_limit_fails(settings):
    rows = go(FakeMM(settings, cpu="max 100000"), settings)
    assert (rows[-1].check, rows[-1].verdict) == ("cpu.max", "FAIL")
    assert "not '1000000 1000000'" in rows[-1].reason


def test_a_refused_launch_is_a_fail_row_and_still_cleans(settings):
    host = FakeMM(settings, refuse=True)
    (row,) = go(host, settings)
    assert (row.check, row.verdict) == ("launch", "FAIL")
    assert "vm launch container" in row.reason and "Error (host): no" in row.reason
    assert any(
        c.startswith(f"docker exec minimega rm -rf /phenix/images/{NS}") for c in calls(host)
    )
    assert "docker rm -f cid1" in calls(host)


def test_a_vm_that_never_runs_fails_with_what_it_saw(settings):
    host = FakeMM(settings, type="kvm")
    (row,) = go(host, settings)
    assert (row.check, row.verdict) == ("launch", "FAIL")
    assert "not RUNNING as a container" in row.reason and "'type': 'kvm'" in row.reason


def test_a_cgroup_and_netns_link_left_behind_fail_the_cleanup_row(settings):
    rows = go(FakeMM(settings, cg_left=True, ns_left=True), settings)
    assert (rows[-1].check, rows[-1].verdict) == ("kill cleans up", "FAIL")
    assert "cgroup dirs ['7'], new netns links ['meganet_9']" in rows[-1].reason


def test_the_polling_waits_up_to_the_time_set(settings, monkeypatch):
    slept = []
    monkeypatch.setattr(mm_container.time, "sleep", slept.append)
    monkeypatch.setenv("BURGER_MMCTR_SECONDS", "0")
    host = FakeMM(settings, type="kvm")
    go(host, settings)
    assert slept == []
    clock = iter(range(0, 100))
    monkeypatch.setattr(mm_container.time, "time", lambda: next(clock))
    monkeypatch.setenv("BURGER_MMCTR_SECONDS", "3")
    go(FakeMM(settings, type="kvm"), settings)
    assert slept and set(slept) == {1}


def test_an_empty_vm_info_is_an_error(settings):
    host = FakeMM(settings)
    host.knobs["refuse"] = False
    probe = mm_container.Probe(host, settings, CG)
    with pytest.raises(Exception, match="vm info lists no VM"):
        probe.info()


def guard_run(tmp_path, cmdline, controls, pidfile=True, exe="x is delegated to minimega"):
    """The real GUARD in sh against a fake minimega container tree."""
    tmp_path.mkdir(exist_ok=True)
    cg = tmp_path / "cg"
    cg.mkdir(exist_ok=True)
    if controls is not None:
        (cg / "cgroup.controllers").write_text("cpu memory\n")
        (cg / "cgroup.subtree_control").write_text(controls)
    base = tmp_path / "base"
    base.mkdir(exist_ok=True)
    if pidfile:
        (base / "minimega.pid").write_text("42\n")
    (tmp_path / "cmdline").write_bytes(cmdline.replace("CG", str(cg)).encode().replace(b" ", b"\0"))
    (tmp_path / "exe").write_text(exe)
    script = mm_container.GUARD.replace('"/proc/$p/cmdline"', f'"{tmp_path}/cmdline"')
    script = script.replace('"/proc/$p/exe"', f'"{tmp_path}/exe"')
    env = {"PATH": "/usr/bin:/bin", "MM_BASE": str(base)}
    out = subprocess.run(["sh", "-c", script], env=env, capture_output=True, text=True)
    return out.stdout.strip().replace(str(cg), "CG")


def test_guard_script_says_ok_when_cpu_and_memory_are_delegated(tmp_path):
    got = guard_run(tmp_path, "/opt/minimega -nostdin -cgroup=CG -x", "cpu memory\n")
    assert got == "ok CG"
    assert guard_run(tmp_path, "m -cgroup=CG", "memory cpu pids\n") == "ok CG"


@pytest.mark.parametrize("controls", ["", "cpu\n", "memory\n", "cpuset io\n"])
def test_guard_script_says_no_when_a_controller_is_missing(tmp_path, controls):
    got = guard_run(tmp_path, "m -cgroup=CG", controls)
    assert got.startswith("no: CG does not give ") and "predates #1786" in got


def test_guard_script_says_no_on_cgroup_v1_or_without_a_flag_or_pidfile(tmp_path):
    assert guard_run(tmp_path, "m -cgroup=CG", None) == "no: CG is not cgroup v2"
    assert guard_run(tmp_path, "m -x", "cpu memory\n") == "no: minimega has no -cgroup flag"
    got = guard_run(tmp_path / "x", "m -cgroup=CG", "cpu memory\n", pidfile=False)
    assert got.startswith("no: cannot read ") and got.endswith("/minimega.pid")


def test_guard_script_says_no_for_an_old_binary_even_with_the_controllers_on(tmp_path):
    got = guard_run(tmp_path, "m -cgroup=CG", "cpu memory pids\n", exe="old minimega")
    assert got == "no: this minimega binary predates #1786"


def test_the_guard_reads_the_last_line_of_its_output(settings):
    rows = go(FakeMM(settings, guard=f"noise\n{OK}\n"), settings)
    assert rows[0].verdict == "ok"


@pytest.mark.parametrize(
    "fail", ["docker create", "docker exec minimega mkdir", "sh -c docker export"]
)
def test_a_failing_setup_command_is_a_launch_failure(settings, fail):
    host = FakeMM(settings, fail=(fail,))
    (row,) = go(host, settings)
    assert (row.check, row.verdict) == ("launch", "FAIL")
    assert "boom" in row.reason
    assert not any("vm launch" in m for m in mm_cmds(host))


def test_commands_that_may_fail_do_not_stop_the_probe(settings):
    fail = (
        "docker exec minimega printenv",
        "docker exec minimega ls",
        "docker exec minimega rm",
        "docker rm",
    )
    host = FakeMM(settings, fail=fail)
    rows = go(host, settings)
    assert [r.verdict for r in rows] == ["ok"] * 6
    assert any("filesystem /tmp/minimega/files/" in c for c in calls(host))
    assert "docker rm -f cid1" in calls(host)


def test_a_failing_image_lookup_says_to_set_one(settings):
    (row,) = go(FakeMM(settings, fail=("docker inspect",)), settings)
    assert "BURGER_MMCTR_IMAGE" in row.reason


def test_a_failing_ls_of_cgroups_after_the_kill_is_no_directory(settings):
    rows = go(FakeMM(settings, fail=("docker exec minimega ls /sys",)), settings)
    assert rows[-1].verdict == "ok"


def test_only_a_cgroup_directory_left_fails_the_cleanup(settings):
    row = go(FakeMM(settings, cg_left=True), settings)[-1]
    assert (row.verdict, row.reason) == (
        "FAIL",
        "BurgerError: cgroup dirs ['7'], new netns links []",
    )


def test_only_a_netns_link_left_fails_the_cleanup(settings):
    row = go(FakeMM(settings, ns_left=True), settings)[-1]
    assert row.reason == "BurgerError: cgroup dirs [], new netns links ['meganet_9']"


def test_no_time_set_stops_at_the_first_look(settings, monkeypatch):
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        assert len(sleeps) < 5

    monkeypatch.setattr(mm_container.time, "sleep", sleep)
    monkeypatch.setattr(mm_container.time, "time", lambda: 100)
    monkeypatch.setenv("BURGER_MMCTR_SECONDS", "0")
    (row,) = go(FakeMM(settings, type="kvm"), settings)
    assert row.verdict == "FAIL" and sleeps == []
