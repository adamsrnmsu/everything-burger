import contextlib
import dataclasses
import json
import os
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest
from loguru import logger

from burger import cli, config, experiment
from burger import verify as v
from burger.cli import main
from burger.compose import compose
from burger.config import BurgerError, Settings
from burger.items import STAGES, load_item
from burger.switchboard import load_switchboard
from tests.fakes import FakeHost, StrictHost, watch_loud

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.usefixtures("vm_password")


@pytest.fixture(autouse=True)
def at_root(monkeypatch, tmp_path):
    monkeypatch.setenv("BURGER_WORK", str(tmp_path))


def test_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("burger ")


def test_list_shows_boards_and_items(capsys, monkeypatch):
    from rich.console import Console

    monkeypatch.setattr(cli, "out", Console(width=200))  # no cell wraps a word
    assert main(["list"]) == 0
    text = capsys.readouterr().out
    assert "integrate" in text
    assert "health/field-device" in text
    assert "validate-only" in text


def test_list_shows_branch_boards(capsys, monkeypatch):
    b = dataclasses.replace(
        load_switchboard("baseline", Settings.from_env()),
        apps_prs=[159, 161],
        apps_branch={"branch": "integration", "remote": "fork"},
        bennu={"branch": "main", "remote": "upstream"},
    )
    monkeypatch.setattr(cli, "all_switchboards", lambda s: ["x"])
    monkeypatch.setattr(cli, "load_switchboard", lambda n, s: b)
    assert main(["list"]) == 0
    text = " ".join(capsys.readouterr().out.split())
    assert "integration (159, 161)" in text and "bennu upstream/main" in text


def test_synthetic_manifest_names_the_branch_source():
    b = dataclasses.replace(
        load_switchboard("baseline", Settings.from_env()),
        apps_branch={"branch": "integration", "remote": "fork"},
        bennu={"branch": "main", "remote": "upstream"},
    )
    man = cli._synthetic_manifest(b)
    assert man["apps"]["branch"] == "integration" and man["apps"]["remote"] == "fork"
    assert man["bennu"]["branch"] == "main" and "pr" not in man["bennu"]


@pytest.mark.parametrize("kind", list(cli.KIND_DIRS))
def test_new_template_loads(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(config, "_checkout", lambda: tmp_path)
    assert main(["new", kind, "thing"]) == 0
    path = tmp_path / cli.KIND_DIRS[kind] / "thing.yaml"
    item = load_item(
        f"{cli.KIND_DIRS[kind]}/thing" if kind != "scorch" else "thing", Settings.from_env()
    )
    assert item.path == path
    assert item.name == "thing"
    assert item.routes == []


def test_new_refuses_overwrite(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(config, "_checkout", lambda: tmp_path)
    assert main(["new", "scorch", "thing"]) == 0
    assert main(["new", "scorch", "thing"]) == 1
    assert "already exists" in capsys.readouterr().err


def test_new_rejects_path_names(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_checkout", lambda: tmp_path)
    assert main(["new", "app", "../evil"]) == 1
    assert not (tmp_path.parent / "evil.yaml").exists()


def test_check_offline(tmp_path, topologies, monkeypatch):
    monkeypatch.setenv("BURGER_TOPOLOGIES", str(topologies))
    assert main(["check", "pybennu"]) == 0
    check = tmp_path / "pybennu" / "check"
    assert json.loads((check / "topology.json").read_text())["metadata"]["name"] == "ebwes-pybennu"
    assert "scorch" in (check / "scenario.json").read_text()


def test_check_without_topologies_is_one_line(monkeypatch, capsys):
    monkeypatch.delenv("BURGER_TOPOLOGIES", raising=False)
    assert main(["check", "pybennu"]) == 1
    assert "BURGER_TOPOLOGIES" in capsys.readouterr().err


def test_error_is_one_line(capsys):
    assert main(["check", "nosuch"]) == 1
    err = capsys.readouterr().err
    assert "no switchboard 'nosuch'" in err
    assert "Traceback" not in err


def test_switchboard_name_cannot_traverse(capsys):
    assert main(["check", "../routes/site"]) == 1
    assert "no switchboard" in capsys.readouterr().err


def test_usage_error_exits_2(capsys):
    assert main(["bogus"]) == 2
    assert main([]) == 2


def test_banner_suppressed_when_not_tty(capsys):
    main(["list"])
    assert "____" not in capsys.readouterr().out


def test_uncaught_urlerror_is_one_red_line(monkeypatch, capsys):
    def boom(*_):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cli.vcs, "prs", boom)
    assert main(["prs"]) == 1
    err = capsys.readouterr().err
    assert "connection refused" in err
    assert "Traceback" not in err


def test_preflight_api_failure_is_a_row_not_a_crash(monkeypatch, capsys):
    host = FakeHost()

    def refuse(_path):
        raise urllib.error.URLError("refused")

    host.api = refuse
    monkeypatch.setattr(cli, "Host", lambda *_a: host)
    assert main(["preflight", "--linux-only"]) == 1
    assert "REST API" in capsys.readouterr().out


def test_results_table_keeps_bracket_text():
    from rich.console import Console

    from burger.checks import Row
    from burger.ui import results_table

    c = Console(width=120, record=True)
    c.print(results_table([Row("i", "c", "FAIL", "[docs] x [/path]", [])]))
    assert "[docs] x [/path]" in c.export_text()


def _fake_run_chain(monkeypatch, board):
    """`burger run <board>` on a FakeHost: real steps, fake docker builds and SCORCH results."""
    golden = ROOT / "tests" / "golden"
    monkeypatch.setenv("BURGER_SITE_TOPOLOGY", str(golden / "site-topology.yaml"))
    monkeypatch.setenv("BURGER_SITE_SCENARIO", str(golden / "site-scenario.yaml"))
    monkeypatch.setenv("BURGER_MINIMEGA_CONTAINER", "")
    monkeypatch.setenv("BURGER_SITE_PROVIDER", "pp1")
    # FakeHost's rev-parse prints nothing, so the synced apps head is "".
    done = subprocess.CompletedProcess([], 0, json.dumps({"apps": ""}), "")
    host = FakeHost({"docker exec phenix cat /tmp/burger/installed.json": done})
    exp = f"ebwes-{board}"
    host.api_responses = {
        f"/experiments/{exp}": {"running": True},
        f"/experiments/{exp}/vms": {"vms": [{"name": "a", "state": "running"}]},
    }

    def bennu_build(_host, _wt, out, man, *_a):
        man["bennu"]["wheel"] = "pybennu-1-py3-none-any.whl"

    def all_ok(res, settings, _host, i, since=""):
        _, runs = compose(res, json.loads((settings.work / board / "manifest.json").read_text()))
        return {(c, st): [{"return": ""}] for st in STAGES for c in runs[i].get(st, [])}

    monkeypatch.setattr(experiment, "build_bennu", bennu_build)
    monkeypatch.setattr(experiment, "collect", all_ok)
    monkeypatch.setattr(v, "collect", all_ok)
    monkeypatch.setattr(v, "run_checks", lambda *_a: [])  # no real SCORCH output files
    monkeypatch.setattr(cli, "Host", lambda *_a: host)
    return host


def test_run_site_route_reaches_report_and_down(tmp_path, monkeypatch, capsys):
    host = _fake_run_chain(monkeypatch, "rtds")
    assert main(["--quiet", "run", "rtds", "--settle", "0", "--timeout", "1"]) == 0
    man = json.loads((tmp_path / "rtds" / "manifest.json").read_text())
    assert man["topologies"] is None
    report = (tmp_path / "rtds" / "report.md").read_text()
    assert "topologies: `site route`" in report and "**PASS**" in report
    # down ran last: after its config delete only the minimega teardown check and the
    # restores' label checks, then the image clean
    last = max(i for i, c in enumerate(host.calls) if c[3:6] == ["phenix", "config", "delete"])
    after = host.calls[last + 1 :]
    cleaned = after.index(["docker", "ps", "-aq", "--no-trunc"])
    assert all(c[:2] == ["docker", "inspect"] or "minimega" in c for c in after[:cleaned])


def test_run_renders_before_build(tmp_path, monkeypatch, capsys):
    host = _fake_run_chain(monkeypatch, "rtds")
    monkeypatch.setenv("BURGER_SITE_PROVIDER", "nosuch-vm")
    assert main(["--quiet", "run", "rtds", "--settle", "0", "--timeout", "1"]) == 1
    assert "not in the topology" in capsys.readouterr().err
    assert not any(c[:2] in (["docker", "run"], ["docker", "build"]) for c in host.calls)


def test_user_facing_text_says_switchboards():
    import burger

    assert "round" not in cli._parser().description + burger.__doc__
    assert "rounds need" not in Path(cli.__file__).read_text()


def test_banner_draws_the_mascot():
    from io import StringIO

    from rich.console import Console

    from burger import ui

    buf = StringIO()
    ui.banner(Console(file=buf, force_terminal=True, color_system="truecolor", width=100))
    out = buf.getvalue()
    assert "|____/" in out  # the figlet B
    assert "\x1b[38;2;" in out  # the truecolor art, not plain text
    assert len(ui.MASCOT.plain.splitlines()) == 41


# ---------------------------------------------------------------- site profile (preflight, CLI)

SITE = """
ca_certs: [{ca}]
mirrors:
  registry: reg.site/
  pypi: https://pypi.site/simple
  apt: https://apt.site/ubuntu
  go: https://go.site
  git: {{"https://github.com/": "https://gitlab.site/gh/"}}
"""


def _site_env(tmp_path, monkeypatch, extra=""):
    cert = tmp_path / "ca.pem"
    cert.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    cfg = tmp_path / "site.yaml"
    cfg.write_text(SITE.format(ca=cert) + extra)
    monkeypatch.setenv("BURGER_SITE_CONFIG", str(cfg))
    return cfg


def _preflight_host(monkeypatch, site):
    host = FakeHost(site=site)
    host.api = lambda _p: {}
    monkeypatch.setattr(cli, "Host", lambda *_a: host)
    return host


def test_preflight_site_rows(monkeypatch, tmp_path, capsys):
    from burger.site import load_site

    cfg = _site_env(tmp_path, monkeypatch)
    host = _preflight_host(monkeypatch, load_site())
    probes = {}

    stricts = {}

    def fake_probe(url, site, bundle, timeout=15, strict=False):
        probes[url] = bundle
        stricts[url] = strict
        return "connection refused" if "apt.site" in url else None

    monkeypatch.setattr(cli, "probe", fake_probe)
    main(["--quiet", "preflight", "--linux-only"])
    out = capsys.readouterr().out
    assert f"site file {cfg}" in out.replace("\n", "") or "site file" in out
    assert "CA bundle (1 certs)" in out
    assert "registry mirror" in out and "pypi mirror" in out and "go mirror" in out
    assert "apt mirror" in out and "connection refused" in out
    assert "git mirror" in out
    assert ["docker", "pull", "reg.site/ubuntu:22.04"] in host.calls
    assert any(c[0] == "git" and "ls-remote" in c for c in host.calls)
    assert "https://apt.site/ubuntu/dists/jammy/Release" in probes
    # apt's Release file must exist (a 404 fails); mirror roots may 404 and still work
    assert {u for u, strict in stricts.items() if strict} == {
        "https://apt.site/ubuntu/dists/jammy/Release"
    }


def test_preflight_gosumdb_off_warns(monkeypatch, tmp_path, capsys):
    from burger.site import load_site

    _site_env(tmp_path, monkeypatch, '  gosumdb: "off"\n')
    _preflight_host(monkeypatch, load_site())
    monkeypatch.setattr(cli, "probe", lambda *_a, **_k: None)
    main(["--quiet", "preflight", "--linux-only"])
    out = capsys.readouterr().out
    assert "GOSUMDB=off" in out and "WARN" in out


def test_preflight_no_site_no_rows(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("BURGER_SITE_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    _preflight_host(monkeypatch, None)
    main(["--quiet", "preflight", "--linux-only"])
    assert "site file" not in capsys.readouterr().out


def test_bad_site_file_one_line(monkeypatch, tmp_path, capsys):
    cfg = tmp_path / "site.yaml"
    cfg.write_text("mirror: {}\n")
    monkeypatch.setenv("BURGER_SITE_CONFIG", str(cfg))
    assert main(["--quiet", "list"]) == 1
    err = capsys.readouterr().err
    assert "'mirror'" in err and "Traceback" not in err


def test_main_passes_the_site_to_host(monkeypatch, tmp_path):
    _site_env(tmp_path, monkeypatch)
    seen = {}

    def capture(settings, site=None):
        seen["site"] = site
        return FakeHost(site=site)

    monkeypatch.setattr(cli, "Host", capture)
    main(["--quiet", "list"])
    assert seen["site"] is not None and seen["site"].mirrors["registry"] == "reg.site/"


def test_preflight_redacts_mirror_tokens(monkeypatch, tmp_path, capsys):
    from burger.site import load_site

    cert = tmp_path / "ca.pem"
    cert.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    cfg = tmp_path / "site.yaml"
    cfg.write_text(
        f"ca_certs: [{cert}]\nmirrors:\n  pypi: https://u:tok@pypi.site/simple\n"
        "  git: {'https://github.com/': 'https://u:tok@git.site/'}\n"
    )
    monkeypatch.setenv("BURGER_SITE_CONFIG", str(cfg))
    host = _preflight_host(monkeypatch, load_site())
    host.responses["git"] = subprocess.CompletedProcess(
        [], 128, "", "fatal: https://u:tok@git.site/"
    )
    monkeypatch.setattr(cli, "probe", lambda *_a, **_k: None)
    main(["--quiet", "preflight", "--linux-only"])
    assert "tok" not in capsys.readouterr().out


def test_first_cap_flag_defaults_to_600():
    p = cli._parser()
    assert p.parse_args(["scorch", "baseline"]).first_cap == 600
    assert p.parse_args(["run", "baseline", "--first-cap", "5"]).first_cap == 5


def _site_rows_of(host):
    from burger.checks import Row

    rows = []

    def chk(label, ok, hint=""):
        rows.append(Row("-", label, "ok" if ok else "FAIL", "" if ok else hint, []))

    cli._site_rows(host, rows, chk)
    return rows


def test_preflight_fails_a_bundle_that_cannot_verify_a_public_host(monkeypatch, tmp_path):
    from burger.site import load_site

    _site_env(tmp_path, monkeypatch)
    host = FakeHost(site=load_site())
    seen = []

    def fake_probe(url, site, bundle, timeout=15, **_k):
        seen.append(url)
        if "pypi.org" in url:
            return "[SSL: CERTIFICATE_VERIFY_FAILED] unable to get local issuer certificate"

    monkeypatch.setattr(cli, "probe", fake_probe)
    (row,) = [r for r in _site_rows_of(host) if "pypi.org" in r.check]
    assert "https://pypi.org/simple/" in seen
    assert row.verdict == "FAIL"
    assert "ca-certificates.crt" in row.reason and "whole trust store" in row.reason


def test_preflight_unreachable_public_host_only_warns(monkeypatch, tmp_path):
    from burger.site import load_site

    _site_env(tmp_path, monkeypatch)
    host = FakeHost(site=load_site())
    monkeypatch.setattr(
        cli, "probe", lambda url, *_a, **_k: "timed out" if "pypi.org" in url else None
    )
    (row,) = [r for r in _site_rows_of(host) if "pypi.org" in r.check]
    assert row.verdict == "WARN" and "ca-certificates.crt" not in row.reason


def test_preflight_warns_on_leftover_taps_and_ovs_ports(monkeypatch):
    monkeypatch.setenv("BURGER_MINIMEGA_CONTAINER", "")  # native: no docker exec prefix
    host = FakeHost(
        {
            "ip -o link": subprocess.CompletedProcess(
                [], 0, "1: lo: <X>\n7: ebwes-metadata-0: <X>\n8: eth0@if9: <X>\n", ""
            ),
            "ovs-vsctl list-ports": subprocess.CompletedProcess([], 0, "mega_tap0\nvx0\n", ""),
        }
    )
    rows = []
    cli._leftover_rows(host, rows)
    (row,) = rows
    assert row.verdict == "WARN" and "mega_tap0" not in row.reason
    assert "sudo ip link delete ebwes-metadata-0" in row.reason
    assert "sudo ovs-vsctl --if-exists del-port mega_bridge vx0" in row.reason


def test_preflight_clean_or_ovs_less_host_has_no_leftover_row(monkeypatch):
    monkeypatch.setenv("BURGER_MINIMEGA_CONTAINER", "")
    rows = []
    cli._leftover_rows(FakeHost(), rows)
    host = FakeHost({"ovs-vsctl": subprocess.CompletedProcess([], 127, "", "not found")})
    cli._leftover_rows(host, rows)
    assert rows == []


def test_summary_panel_counts_steps_and_no_yellow_without_warnings():
    from rich.console import Console

    from burger.checks import Row
    from burger.ui import summary_panel

    rows = [Row("a", "x", "ok", "", []), Row("b", "y", "FAIL", "bad", [])]
    con = Console(width=120, record=True)
    con.print(summary_panel("main", rows, "work/main/report.md", {"sync": 12, "up": 130}, True))
    text = con.export_text()
    assert "1 ok" in text and "1 FAIL" in text and "WARN" not in text
    assert "sync 0:12 · up 2:10   total 2:22" in text
    assert "experiment left up" in text


def test_sync_minimega_flag_reaches_the_board(monkeypatch):
    seen = []
    monkeypatch.setattr(cli.vcs, "sync", lambda res, s, host: seen.append(res.board))
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "sync", "baseline", "--minimega", "pr:1782"]) == 0
    assert main(["--quiet", "sync", "baseline"]) == 0
    assert [(b.minimega, b.minimega_from) for b in seen] == [
        ({"pr": 1782}, "flag"),
        (None, "board"),
    ]
    args = cli._parser().parse_args(["run", "baseline", "--minimega", "branch:x@upstream"])
    assert args.minimega == "branch:x@upstream"


def test_phenix_flag_reaches_sync_and_run(monkeypatch):
    seen = []
    monkeypatch.setattr(cli.vcs, "sync", lambda res, s, host: seen.append(res.board))
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "sync", "baseline", "--phenix", "pr:576"]) == 0
    assert (seen[0].phenix, seen[0].phenix_from) == ({"pr": 576}, "flag")
    args = cli._parser().parse_args(["run", "baseline", "--phenix", "pr:576"])
    assert args.phenix == "pr:576"


def test_bad_minimega_flag_is_one_line(monkeypatch, capsys):
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "sync", "baseline", "--minimega", "tag:v1"]) == 1
    assert "pr:N or branch:NAME" in capsys.readouterr().err


def test_summary_says_minimega_stays_swapped_when_left_up():
    from rich.console import Console

    from burger.ui import summary_panel

    def text(**kw):
        c = Console(width=200, record=True)
        c.print(summary_panel("x", [], "r.md", **kw))
        return c.export_text()

    assert "minimega stays swapped until ./burger down x" in text(left_up=True, swapped="minimega")
    assert "phenix stays swapped" in text(left_up=True, swapped="phenix")
    assert "minimega and phenix stay swapped" in text(left_up=True, swapped="minimega and phenix")
    assert "minimega" not in text(left_up=True)
    assert "minimega" not in text(left_up=False, swapped="minimega")


@pytest.mark.parametrize(
    "label,fails_at,hinted",
    [
        ("c" * 40, "install", True),  # install died after the swap (burger-1en)
        (None, "install", False),  # install died before it
        ("c" * 40, "up", True),
        ("c" * 40, "scorch", True),
        ("c" * 40, "build", False),  # not a step that swaps or uses minimega
        (None, "up", False),
    ],
)
def test_run_error_says_minimega_stays_swapped(monkeypatch, capsys, label, fails_at, hinted):
    """The hint follows the running container's label, not the manifest: only the container
    knows whether install got as far as the swap."""

    def one(args, s, host, name):
        if args.cmd == fails_at:
            raise config.BurgerError("boom")

    labels = json.dumps({"burger.minimega": label} if label else {})
    host = FakeHost(
        {
            "docker inspect -f {{json .Config.Labels}} minimega": subprocess.CompletedProcess(
                [], 0, labels, ""
            )
        }
    )
    monkeypatch.setattr(cli, "_one", one)
    monkeypatch.setattr(cli, "render", lambda *a: None)
    no_topology = SimpleNamespace(
        route=SimpleNamespace(topology_dir=None), board=SimpleNamespace(keep=False)
    )
    monkeypatch.setattr(cli, "_board", lambda *a, **k: no_topology)
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda *a: {})
    monkeypatch.setattr(cli, "_salvage_fdlogs", lambda *a: None)
    monkeypatch.setattr(cli, "Host", lambda *a: host)
    assert main(["--quiet", "run", "baseline"]) == 1
    err = capsys.readouterr().err
    assert "burger: boom" in err
    assert ("minimega stays swapped until ./burger down baseline" in err) is hinted


def test_a_busy_board_refuses_a_second_command(settings, monkeypatch, capsys):
    """Two burger processes on one board share its work dir and experiment: the second fails
    fast, naming the first (burger-8o5)."""
    ran = []
    monkeypatch.setattr(cli, "_one", lambda args, s, host, name: ran.append(args.cmd) or 0)
    monkeypatch.setattr(cli, "Host", lambda *a: FakeHost(settings=settings))
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls, root=None: settings))
    with cli.board_lock(settings, "baseline"):
        assert main(["--quiet", "down", "baseline"]) == 1
        err = capsys.readouterr().err
        assert "switchboard 'baseline' is busy" in err and f"pid {os.getpid()}" in err
        assert ran == []
        assert main(["--quiet", "down", "main"]) == 0  # another board is free
    assert main(["--quiet", "down", "baseline"]) == 0  # released
    assert ran == ["down", "down"]


def test_the_board_lock_is_released_when_the_command_fails(settings):
    with pytest.raises(BurgerError), cli.board_lock(settings, "baseline"):
        raise BurgerError("boom")
    with cli.board_lock(settings, "baseline"):
        pass


def test_run_view_marks_verify_failed_when_it_raises(monkeypatch):
    """A crash inside verify must not leave the step 'running' in the last frame."""
    marks = []
    view = SimpleNamespace(
        start=lambda n: marks.append((n, "start")), finish=lambda n, ok=True: marks.append((n, ok))
    )
    no_topology = SimpleNamespace(
        route=SimpleNamespace(topology_dir=None), board=SimpleNamespace(keep=False)
    )
    monkeypatch.setattr(cli, "_one", lambda *a: None)
    monkeypatch.setattr(cli, "render", lambda *a: None)
    monkeypatch.setattr(cli, "_board", lambda *a, **k: no_topology)
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda *a: {})
    monkeypatch.setattr(cli.vcs, "board_dir", lambda *a: None)

    def boom(*a):
        raise config.BurgerError("verify broke")

    monkeypatch.setattr(cli, "_verify", boom)
    args = SimpleNamespace(board="baseline", linux_only=False, route=None, keep=False)
    with pytest.raises(config.BurgerError):
        cli._run_steps(args, SimpleNamespace(phenix_dir="/phenix"), None, view)
    assert marks[-2:] == [("verify", "start"), ("verify", False)]


@pytest.mark.parametrize(
    "labels,named",
    [
        ({"burger.phenix": "c" * 40}, "phenix stays swapped until ./burger down b"),
        (
            {"burger.minimega": "c" * 40, "burger.phenix": "c" * 40},
            "minimega and phenix stay swapped until ./burger down b",
        ),
    ],
)
def test_warn_swapped_names_a_swapped_phenix(settings, labels, named):
    def inspect(ctr):  # each container carries only its own label
        mine = {k: v for k, v in labels.items() if k == f"burger.{ctr}"}
        return subprocess.CompletedProcess([], 0, json.dumps(mine), "")

    host = FakeHost(
        {
            f"docker inspect -f {{{{json .Config.Labels}}}} {c}": inspect(c)
            for c in ("minimega", "phenix")
        }
    )
    seen = []
    sink = logger.add(lambda m: seen.append(str(m)))
    try:
        cli._warn_swapped(settings, host, "b")
    finally:
        logger.remove(sink)
    assert any(named in m for m in seen)


def _spy_steps(monkeypatch):
    """Every step function `_one` can call, recording (name, args)."""
    calls = []

    def spy(name, ret=None):
        return lambda *a, **k: calls.append((name, a, k)) or ret

    for name in ("build", "install", "up", "scorch", "down", "services"):
        monkeypatch.setattr(cli.experiment, name, spy(name))
    monkeypatch.setattr(cli.minimega, "restore", spy("mm_restore"))
    monkeypatch.setattr(cli.phenix, "restore", spy("px_restore"))
    monkeypatch.setattr(cli.vcs, "sync", spy("sync"))
    monkeypatch.setattr(cli, "bennu_check", spy("bennu_check"))
    monkeypatch.setattr(cli, "_verify", spy("verify", 7))
    return calls


def _step_main(monkeypatch, settings, *argv):
    monkeypatch.setattr(cli, "Host", lambda *a: FakeHost(settings=settings))
    monkeypatch.setattr(cli.Settings, "from_env", classmethod(lambda cls, root=None: settings))
    return main(["--quiet", *argv])


def test_each_step_command_calls_its_experiment_step(settings, monkeypatch):
    calls = _spy_steps(monkeypatch)
    for argv in (["build", "baseline"], ["install", "baseline"]):
        assert _step_main(monkeypatch, settings, *argv) == 0
    assert _step_main(monkeypatch, settings, "up", "baseline", "--timeout", "5") == 0
    assert _step_main(
        monkeypatch, settings, "scorch", "baseline", "--run", "2", "--settle", "3",
        "--first-cap", "4",
    ) == 0  # fmt: skip
    assert [n for n, _, _ in calls] == ["build", "install", "up", "scorch"]
    assert all(a[1] is settings and a[0].board.name == "baseline" for _, a, _ in calls)
    assert calls[2][1][3:] == (5,)
    assert calls[3][1][3:] == (2, 3) and calls[3][2] == {"first_cap": 4}


def test_down_stops_services_then_restores_minimega_and_phenix(settings, monkeypatch):
    calls = _spy_steps(monkeypatch)
    assert _step_main(monkeypatch, settings, "down", "baseline") == 0
    assert [n for n, _, _ in calls] == ["down", "services", "mm_restore", "px_restore"]
    assert calls[1][1][3] == "stop"
    assert [len(a) for _, a, _ in calls] == [2, 4, 2, 2]


def test_verify_step_returns_the_verify_exit_code(settings, monkeypatch):
    _spy_steps(monkeypatch)
    assert _step_main(monkeypatch, settings, "verify", "baseline") == 7


def test_steps_after_up_follow_the_state_linux_only_flag(settings, monkeypatch):
    """scorch/verify/down/probe use the flag the experiment was brought up with; build does
    what its own flag says."""
    _spy_steps(monkeypatch)
    seen = []
    real = cli._board
    monkeypatch.setattr(
        cli, "_board", lambda s, n, lo=False, **k: seen.append(lo) or real(s, n, lo, **k)
    )
    (settings.work / "baseline").mkdir()
    (settings.work / "baseline" / "state.json").write_text('{"linux_only": true}')
    for cmd in ("scorch", "verify", "down"):
        assert _step_main(monkeypatch, settings, cmd, "baseline") in (0, 7)
    assert seen == [True, True, True]
    seen.clear()
    _step_main(monkeypatch, settings, "build", "baseline")
    _step_main(monkeypatch, settings, "build", "baseline", "--linux-only")
    assert seen == [False, True]


def test_route_flag_reaches_the_board(settings, monkeypatch):
    _spy_steps(monkeypatch)
    seen = []
    real = cli._board
    monkeypatch.setattr(
        cli, "_board", lambda s, n, lo=False, **k: seen.append(k["route"]) or real(s, n, lo, **k)
    )
    _step_main(monkeypatch, settings, "build", "baseline", "--route", "waterway")
    assert seen == ["waterway"]


def test_bennu_check_needs_a_bennu_build(settings, monkeypatch, capsys):
    calls = _spy_steps(monkeypatch)
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda s, n: {"bennu": None})
    assert _step_main(monkeypatch, settings, "bennu-check", "baseline") == 1
    assert "switchboard 'baseline' has no bennu build" in capsys.readouterr().err
    assert calls == []
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda s, n: {"bennu": {"sha": "x"}})
    assert _step_main(monkeypatch, settings, "bennu-check", "baseline") == 0
    assert calls[0][0] == "bennu_check"
    assert calls[0][1][1] == settings.work / "baseline" / "bennu"


@pytest.mark.parametrize("verdicts,code", [(["ok", "FAIL"], 1), (["ok", "WARN"], 0)])
def test_probe_exit_code_follows_failures(settings, monkeypatch, capsys, verdicts, code):
    from burger.checks import Row

    got = []
    rows = [Row("-", f"p{i}", v, "", []) for i, v in enumerate(verdicts)]
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda s, n: {"m": 1})
    monkeypatch.setattr(cli.probes, "run", lambda *a: got.append(a[3:]) or rows)
    assert _step_main(monkeypatch, settings, "probe", "baseline", "x", "y") == code
    assert got == [({"m": 1}, ["x", "y"])]
    assert "p0" in capsys.readouterr().out
    _step_main(monkeypatch, settings, "probe", "baseline")
    assert got[-1] == ({"m": 1}, None)


def test_step_exit_code_is_the_worst_board(settings, monkeypatch):
    codes = {"baseline": 0, "main": 1}
    monkeypatch.setattr(cli, "_one", lambda a, s, h, n: codes[n])
    assert _step_main(monkeypatch, settings, "sync", "baseline", "main") == 1


def _cp(rc=0, out="", err=""):
    return subprocess.CompletedProcess([], rc, out, err)


def _preflight_rows(monkeypatch, responses, linux_only=True, api=None):
    """The rows `burger preflight` prints on a FakeHost, as {label: (verdict, reason)}."""
    seen = []
    monkeypatch.setattr(cli, "results_table", lambda rows: seen.extend(rows) or "")
    monkeypatch.setattr(cli.shutil, "which", lambda t: f"/bin/{t}")
    host = StrictHost(responses)
    host.api = api or (lambda _p: {})
    code = cli._preflight(SimpleNamespace(route="waterway", linux_only=linux_only), host.s, host)
    return code, {r.check: (r.verdict, r.reason) for r in seen}, host


def _df(free_kb):
    return f"Filesystem 1K-blocks Used Available\n/dev/x 9 9 {free_kb} 9\n"


HEALTHY = {
    "docker inspect -f {{.State.Running}} phenix": _cp(0, "true\n"),
    "docker exec phenix df": _cp(0, _df(30 * 2**20)),
}


def test_preflight_healthy_host_passes_every_row(monkeypatch):
    code, rows, _ = _preflight_rows(monkeypatch, HEALTHY)
    assert code == 0 and {v for v, _ in rows.values()} == {"ok"}
    assert "git on PATH" in rows and "docker on PATH" in rows
    assert "container 'phenix' running" in rows and "phenix CLI" in rows
    assert "minimega reachable" in rows and "pip in phēnix" in rows
    assert "miniccc in container 'minimega'" in rows
    assert "30 GiB free on /phenix" in rows
    assert any(label.startswith("image ") for label in rows)


@pytest.mark.parametrize(
    "key,resp,label,hint",
    [
        (
            "docker inspect -f {{.State.Running}} phenix",
            _cp(0, "false\n"),
            "container 'phenix' running",
            "set BURGER_PHENIX_CONTAINER",
        ),
        ("docker exec phenix phenix version", _cp(1), "phenix CLI", ""),
        ("docker exec phenix phenix mm version", _cp(1), "minimega reachable", ""),
        (
            "docker exec minimega test -f",
            _cp(1),
            "miniccc in container 'minimega'",
            "set BURGER_MINIMEGA_CONTAINER",
        ),
        ("docker exec phenix python3 -m pip", _cp(1), "pip in phēnix", ""),
    ],
)
def test_preflight_each_failing_probe_fails_its_own_row(monkeypatch, key, resp, label, hint):
    code, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, key: resp})
    assert code == 1
    verdict, reason = rows[label]
    assert verdict == "FAIL" and hint in reason
    assert [k for k, (v, _) in rows.items() if v == "FAIL"] == [label]


def test_preflight_tools_missing_from_path_fail(monkeypatch):
    seen = []
    monkeypatch.setattr(cli, "results_table", lambda rows: seen.extend(rows) or "")
    monkeypatch.setattr(cli.shutil, "which", lambda t: None if t == "docker" else "/bin/git")
    host = StrictHost(HEALTHY)
    host.api = lambda _p: {}
    assert cli._preflight(SimpleNamespace(route="waterway", linux_only=True), host.s, host) == 1
    got = {r.check: r.verdict for r in seen}
    assert (got["git on PATH"], got["docker on PATH"]) == ("ok", "FAIL")


def test_preflight_api_failure_names_the_env_vars(monkeypatch):
    def refuse(_p):
        raise OSError("nope")

    _, rows, _ = _preflight_rows(monkeypatch, HEALTHY, api=refuse)
    verdict, reason = rows["REST API http://localhost:3000/api/v1"]
    assert verdict == "FAIL" and "nope; set BURGER_API / BURGER_TOKEN" in reason


@pytest.mark.parametrize("free_kb,ok", [(20 * 2**20, True), (20 * 2**20 - 1, False)])
def test_preflight_needs_20_gib_free(monkeypatch, free_kb, ok):
    df = _cp(0, _df(free_kb))
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, "docker exec phenix df": df})
    (label,) = [k for k in rows if "GiB free" in k]
    verdict, reason = rows[label]
    assert (verdict == "ok") is ok
    assert ("~20 GiB" in reason) is (not ok)
    assert label == f"{free_kb // 2**20} GiB free on /phenix"


def test_preflight_unreadable_df_counts_as_zero_free(monkeypatch):
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, "docker exec phenix df": _cp(0, "")})
    assert rows["0 GiB free on /phenix"][0] == "FAIL"


def test_preflight_image_hints(monkeypatch):
    """rc 2: missing; other nonzero: unreadable; Windows images say how to get them."""
    probe = "docker exec phenix timeout 60 bash -c"
    routes = cli.load_route("waterway", Settings.from_env())
    win = routes.windows_images[0]
    stock = (routes.images or ["bennu.qc2", "minirouter.qc2"])[0]
    resp = {
        **HEALTHY,
        f"{probe} {cli.READ_PROBE} probe /phenix/images/{stock}": _cp(4),
        f"{probe} {cli.READ_PROBE} probe /phenix/images/{win}": _cp(2),
    }
    _, rows, _ = _preflight_rows(monkeypatch, resp, linux_only=False)
    assert rows[f"image {stock}"][0] == "FAIL" and "unreadable" in rows[f"image {stock}"][1]
    assert rows[f"image {win}"] == ("FAIL", "build it or use --linux-only")
    _, rows, _ = _preflight_rows(monkeypatch, resp, linux_only=True)
    assert f"image {win}" not in rows


def test_preflight_missing_stock_image_has_no_hint(monkeypatch):
    stock = (cli.load_route("waterway", Settings.from_env()).images or ["bennu.qc2"])[0]
    key = f"docker exec phenix timeout 60 bash -c {cli.READ_PROBE} probe /phenix/images/{stock}"
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, key: _cp(2)})
    assert rows[f"image {stock}"] == ("FAIL", "")


def test_preflight_a_stopped_container_fails_its_row_without_raising(monkeypatch):
    stopped = {"docker inspect -f {{.State.Running}} phenix": _cp(1, "")}
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, **stopped})
    assert rows["container 'phenix' running"][0] == "FAIL"


def test_preflight_a_failing_df_counts_as_zero_free(monkeypatch):
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, "docker exec phenix df": _cp(1, "")})
    assert rows["0 GiB free on /phenix"][0] == "FAIL"


def test_preflight_an_unreadable_image_says_so(monkeypatch):
    stock = (cli.load_route("waterway", Settings.from_env()).images or ["bennu.qc2"])[0]
    key = f"docker exec phenix timeout 60 bash -c {cli.READ_PROBE} probe /phenix/images/{stock}"
    _, rows, _ = _preflight_rows(monkeypatch, {**HEALTHY, key: _cp(1)})
    assert "unreadable" in rows[f"image {stock}"][1]


def test_leftover_rows_on_a_real_hosts_semantics(monkeypatch):
    host = StrictHost(
        {
            "docker exec minimega ip -o link": _cp(0, "7: ebwes-a-0: <X>\n"),
            "docker exec minimega ovs-vsctl": _cp(0, "vx0\n"),
        }
    )
    rows = []
    cli._leftover_rows(host, rows)
    (row,) = rows
    assert "leftover ebwes-a-0, vx0" in row.reason
    for failing in (
        {"docker exec minimega ip -o link": _cp(1)},
        {"docker exec minimega ovs-vsctl": _cp(1)},
    ):
        cli._leftover_rows(StrictHost(failing), [])  # check=False: no raise


def _strict_site_rows(monkeypatch, tmp_path, responses=None, extra=""):
    from burger.site import load_site

    _site_env(tmp_path, monkeypatch, extra)
    monkeypatch.setattr(cli, "probe", lambda *_a, **_k: None)
    host = StrictHost(responses, site=load_site())
    return {r.check: (r.verdict, r.reason) for r in _site_rows_of(host)}, host


def test_site_rows_all_pass_on_a_healthy_site(monkeypatch, tmp_path):
    rows, _ = _strict_site_rows(monkeypatch, tmp_path)
    assert {v for v, _ in rows.values()} == {"ok"}
    assert any(k.startswith("site file ") for k in rows)
    assert "CA bundle (1 certs)" in rows
    assert "CA bundle verifies https://pypi.org/simple/" in rows
    assert "git mirror (ls-remote sceptre-phenix-apps)" in rows


def test_site_rows_registry_and_git_failures_say_why(monkeypatch, tmp_path):
    responses = {
        "docker pull": _cp(1),
        "git -c": _cp(128, "", "fatal: nope\n"),
        "git ls-remote": _cp(128, "", "fatal: nope\n"),
    }
    rows, _ = _strict_site_rows(monkeypatch, tmp_path, responses)
    verdict, reason = rows["registry mirror: docker pull reg.site/ubuntu:22.04"]
    assert verdict == "FAIL" and "/etc/docker/certs.d/reg.site/ca.crt" in reason
    assert rows["git mirror (ls-remote sceptre-phenix-apps)"] == ("FAIL", "fatal: nope")


def test_site_rows_registry_host_is_the_part_before_the_path(monkeypatch, tmp_path):
    from burger.site import load_site

    cert = tmp_path / "ca.pem"
    cert.write_text("-----BEGIN CERTIFICATE-----\nX\n-----END CERTIFICATE-----\n")
    cfg = tmp_path / "s.yaml"
    cfg.write_text(f"ca_certs: [{cert}]\nmirrors:\n  registry: reg.site/proj/sub\n")
    monkeypatch.setenv("BURGER_SITE_CONFIG", str(cfg))
    monkeypatch.setattr(cli, "probe", lambda *_a, **_k: None)
    rows = {
        r.check: r for r in _site_rows_of(StrictHost({"docker pull": _cp(1)}, site=load_site()))
    }
    (row,) = [r for k, r in rows.items() if k.startswith("registry mirror")]
    assert "certs.d/reg.site/ca.crt" in row.reason


def _tty_out(monkeypatch, width=100):
    """cli.out as a colour terminal writing to a string, so stray styling shows as escapes."""
    import io

    from rich.console import Console

    buf = io.StringIO()
    monkeypatch.setattr(
        cli, "out", Console(file=buf, force_terminal=True, color_system="standard", width=width)
    )
    return buf


def test_say_prints_its_line_verbatim(monkeypatch):
    buf = _tty_out(monkeypatch)
    cli._say("[red]x[/red] 12 https://a.b")
    assert buf.getvalue() == "[red]x[/red] 12 https://a.b\n"  # no markup, no highlight escapes


def test_check_run_lines_are_printed_verbatim(monkeypatch):
    buf = _tty_out(monkeypatch)
    res = SimpleNamespace(items=[], validate_only=[])
    cli._print_items(res, [{"name": "[red]r[/red] 12", "configure": ["a"], "start": []}])
    text = buf.getvalue()
    assert "run 0 [red]r[/red] 12: configure: a\n" in text


def test_list_rows_are_contiguous_and_show_routes_and_validate_only(monkeypatch):
    buf = _tty_out(monkeypatch, width=120)
    items = [
        SimpleNamespace(
            path=Path("components/a.yaml"), kind="scorch", routes=["r1", "r2"], about="A"
        ),
        SimpleNamespace(path=Path("components/b.yaml"), kind="scorch", routes=[], about="B"),
    ]
    monkeypatch.setattr(cli, "all_items", lambda s: items)
    assert cli._list(None, Settings.from_env(), None) == 0
    lines = [ln for ln in buf.getvalue().splitlines() if "scorch" in ln]
    assert "r1, r2" in lines[0] and "validate-only" not in lines[0]
    assert "validate-only" in lines[1]
    text = buf.getvalue()
    assert text.count("\u251c") == 0 and text.count("\u2523") == 0  # no rule between the rows


def test_list_keeps_the_first_column_on_one_line(monkeypatch):
    import io

    from rich.console import Console

    buf = io.StringIO()
    monkeypatch.setattr(cli, "out", Console(file=buf, width=60))
    long = "x" * 25
    items = [
        SimpleNamespace(
            path=Path(f"components/{long}.yaml"), kind="scorch", routes=[], about="about " * 12
        )
    ]
    monkeypatch.setattr(cli, "all_items", lambda s: items)
    monkeypatch.setattr(cli, "all_switchboards", lambda s: [])
    cli._list(None, Settings.from_env(), None)
    assert long in buf.getvalue()  # the name is never squeezed for the about column


def test_new_twice_in_one_kind_reuses_the_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "_checkout", lambda: tmp_path)
    assert main(["new", "scorch", "one"]) == 0
    assert main(["new", "scorch", "two"]) == 0


def test_prs_shows_a_question_mark_for_an_unknown_head(monkeypatch, capsys):
    rows = [
        {"repo": "r", "number": 3, "head": None, "title": "t", "boards": ["b"], "stale": []},
        {
            "repo": "r",
            "number": 4,
            "head": "0123456789abcdef",
            "title": "u",
            "boards": [],
            "stale": ["b"],
        },
    ]
    monkeypatch.setattr(cli.vcs, "prs", lambda *_a: rows)
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "prs"]) == 0
    text = capsys.readouterr().out
    assert " ? " in text and "0123456789 " in text and "0123456789a" not in text


def test_check_twice_reuses_its_output_dir_and_writes_no_log(tmp_path, topologies, monkeypatch):
    monkeypatch.setenv("BURGER_TOPOLOGIES", str(topologies))
    assert main(["--quiet", "check", "pybennu"]) == 0
    assert main(["--quiet", "check", "pybennu"]) == 0
    assert not (tmp_path / "pybennu" / "burger.log").exists()  # check is offline: no board log


def test_state_linux_only_is_false_without_a_state_file(settings):
    assert cli._state_linux_only(settings, "baseline") is False
    (settings.work / "baseline").mkdir()
    (settings.work / "baseline" / "state.json").write_text("{}")
    assert cli._state_linux_only(settings, "baseline") is False


def test_synthetic_manifest_lists_each_bennu_pr():
    b = dataclasses.replace(
        load_switchboard("baseline", Settings.from_env()), bennu={"prs": [84, 85]}
    )
    man = cli._synthetic_manifest(b)
    assert man["bennu"]["prs"] == {"84": "c" * 40, "85": "c" * 40}


def _verify_with(monkeypatch, settings, verdicts, keep, clock=None):
    from burger.checks import Row

    panel = []
    monkeypatch.setattr(
        cli.verify, "verify", lambda *_a: [Row("-", "c", v, "", []) for v in verdicts]
    )
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda *_a: {"minimega": {"sha": "x"}})
    monkeypatch.setattr(cli, "summary_panel", lambda *a: panel.append(a) or "")
    if clock:
        monkeypatch.setattr(cli.time, "monotonic", clock)
    res = SimpleNamespace(board=SimpleNamespace(name="baseline"))
    code = cli._verify(res, settings, None, {"up": 1.0}, keep)
    return code, panel[0]


@pytest.mark.parametrize(
    "verdicts,keep,code,left_up",
    [
        (["ok"], False, 0, False),
        (["ok"], True, 0, True),
        (["ok"], None, 0, None),
        (["FAIL"], False, 1, True),
        (["FAIL"], None, 1, None),
    ],
)
def test_verify_code_and_left_up(monkeypatch, settings, verdicts, keep, code, left_up):
    got, panel = _verify_with(monkeypatch, settings, verdicts, keep)
    assert got == code
    assert panel[4] == left_up and panel[5] == "minimega"


def test_verify_adds_its_own_duration_to_the_timings(monkeypatch, settings):
    ticks = iter([10.0, 14.0])
    _, panel = _verify_with(monkeypatch, settings, ["ok"], False, clock=lambda: next(ticks))
    assert panel[3] == {"up": 1.0, "verify": 4.0}


def test_run_pipeline_times_each_step_and_prints_rules_without_a_view(monkeypatch):
    ticks = iter(range(0, 100, 3))
    monkeypatch.setattr(cli.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(cli, "_one", lambda *a: 0)
    monkeypatch.setattr(cli, "_render_offline", lambda *a: None)
    buf = _tty_out(monkeypatch)
    args = SimpleNamespace(board="b", linux_only=False, route=None)
    timings = cli._run_pipeline(
        args, None, None, None, SimpleNamespace(start=lambda n: 0, finish=lambda *a, **k: 0)
    )
    assert timings == dict.fromkeys(("sync", "build", "install", "up", "scorch"), 3)
    assert all(f"{c} b" in buf.getvalue() for c in timings)
    buf2 = _tty_out(monkeypatch)
    cli._run_pipeline(
        args, None, None, object(), SimpleNamespace(start=lambda n: 0, finish=lambda *a, **k: 0)
    )
    assert buf2.getvalue() == ""  # a view draws its own steps


def test_run_pipeline_marks_the_failed_step(monkeypatch):
    marks = []

    def one(args, s, host, name):
        if args.cmd == "build":
            raise BurgerError("x")

    monkeypatch.setattr(cli, "_one", one)
    monkeypatch.setattr(cli, "_render_offline", lambda *a: None)
    monkeypatch.setattr(cli, "_warn_swapped", lambda *a: None)
    mark = SimpleNamespace(start=lambda n: 0, finish=lambda n, ok=True: marks.append((n, ok)))
    with pytest.raises(BurgerError):
        cli._run_pipeline(SimpleNamespace(board="b"), None, None, object(), mark)
    assert marks == [("sync", True), ("build", False)]


@pytest.mark.parametrize(
    "code,keep,board_keep,down",
    [
        (0, False, False, True),
        (0, True, False, False),
        (0, False, True, False),  # the board's keep: true is a standing --keep
        (1, False, False, False),
        (1, True, False, False),
    ],
)
def test_run_steps_downs_only_a_passing_unkept_board(monkeypatch, code, keep, board_keep, down):
    calls, kept = [], []
    res = SimpleNamespace(board=SimpleNamespace(keep=board_keep))
    monkeypatch.setattr(cli, "_run_pipeline", lambda *a: {})
    monkeypatch.setattr(cli, "_board", lambda *a, **k: res)
    monkeypatch.setattr(cli, "_verify", lambda *a: kept.append(a[4]) or code)
    monkeypatch.setattr(cli, "_one", lambda args, s, h, n: calls.append(args.cmd))
    buf = _tty_out(monkeypatch)
    args = SimpleNamespace(board="b", linux_only=False, route=None, keep=keep)
    assert cli._run_steps(args, None, None, None) == code
    assert calls == (["down"] if down else [])
    assert kept == [keep or board_keep]  # the summary panel says it was left up
    assert "verify b" in buf.getvalue()


def test_the_lock_file_names_the_holder(settings, monkeypatch):
    import hashlib
    import tempfile

    monkeypatch.setattr(cli.sys, "argv", ["burger", "down", "baseline"])
    tag = hashlib.sha1(str(settings.work).encode()).hexdigest()[:8]
    path = Path(tempfile.gettempdir()) / f"burger-{tag}-baseline.lock"
    with cli.board_lock(settings, "baseline"):
        assert path.read_text() == f"pid {os.getpid()}: burger down baseline"


def test_main_reads_sys_argv_when_given_none(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys, "argv", ["burger", "--version"])
    assert main() == 0
    assert capsys.readouterr().out.startswith("burger ")


def _raises(exc):
    def boom(*_a):
        raise exc

    return boom


def test_main_error_line_is_literal_and_unwrapped(monkeypatch, capsys):
    msg = "bad [/x] " + "word " * 40
    monkeypatch.setattr(cli.vcs, "prs", _raises(BurgerError(msg)))
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "prs"]) == 1
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "bad [/x] " in err  # one line, no markup parsing


def test_main_error_line_is_not_highlighted(monkeypatch):
    import io

    from rich.console import Console

    buf = io.StringIO()
    monkeypatch.setattr(
        cli, "Console", lambda **kw: Console(file=buf, force_terminal=True, color_system="standard")
    )
    monkeypatch.setattr(
        cli.vcs, "prs", lambda *_a: (_ for _ in ()).throw(BurgerError("code 12 here"))
    )
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    assert main(["--quiet", "prs"]) == 1
    assert "\x1b[1;36m12" not in buf.getvalue()  # rich's number highlight


def test_main_without_a_command_prints_usage_and_exits_2(capsys):
    assert main([]) == 2
    assert capsys.readouterr().err.startswith("usage: burger")


@pytest.mark.parametrize(
    "tty,quiet,shown", [(True, False, True), (True, True, False), (False, False, False)]
)
def test_banner_only_on_a_terminal_without_quiet(monkeypatch, tty, quiet, shown):
    drawn = []
    monkeypatch.setattr(cli, "banner", lambda con: drawn.append(con))
    monkeypatch.setattr(cli, "Host", lambda *_a: FakeHost())
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: tty)
    assert main([*(["--quiet"] if quiet else []), "list"]) == 0
    assert bool(drawn) is shown


def test_registry_pull_is_quiet_and_its_failure_is_a_row(monkeypatch, tmp_path):
    from burger.site import load_site

    _site_env(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "probe", lambda *_a, **_k: None)
    host = StrictHost({"docker pull": _cp(1)}, site=load_site())
    loud = watch_loud(host)
    _site_rows_of(host)
    assert any(c[:2] == ["docker", "pull"] for c in host.calls)
    assert not [c for c in loud if c.startswith("docker pull")]


def test_service_rows_a_missing_phenix_cli_or_minimega_is_a_row_not_a_crash(settings):
    host = StrictHost(
        {"docker exec phenix phenix version": _cp(1), "docker exec phenix phenix mm": _cp(1)},
        settings,
    )
    host.api_responses = {"/experiments": {}}
    got = []
    cli._service_rows(host, settings, lambda label, ok, hint="": got.append((label, ok)))
    assert ("phenix CLI", False) in got and ("minimega reachable", False) in got


def test_version_prints_the_text_as_is_not_as_rich_markup(monkeypatch, capsys):
    monkeypatch.setattr(cli, "__version__", "1.0[bold]x")
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "burger 1.0[bold]x"


def test_no_command_prints_usage_to_stderr(capsys):
    assert main([]) == 2
    assert "usage: burger [--quiet] [-v] <command> ...  (burger --help)" in capsys.readouterr().err


def test_service_rows_probe_the_phenix_cli_quietly(settings):
    host = StrictHost({}, settings)
    host.api_responses = {"/experiments": {}}
    loud = watch_loud(host)
    cli._service_rows(host, settings, lambda *a, **k: None)
    assert any(
        c.endswith("phenix version") for c in host.calls and [" ".join(x) for x in host.calls]
    )
    assert not [c for c in loud if c.endswith("phenix version")]


def test_guest_rows_probe_pip_and_the_miniccc_file_quietly(settings):
    host = StrictHost({}, settings)
    loud = watch_loud(host)
    cli._guest_rows(host, settings, lambda *a, **k: None)
    assert any(c[-2:] == ["pip", "--version"] for c in host.calls)
    assert not [c for c in loud if "pip --version" in c]


def test_service_rows_probe_minimega_quietly(settings):
    host = StrictHost({}, settings)
    host.api_responses = {"/experiments": {}}
    loud = watch_loud(host)
    cli._service_rows(host, settings, lambda *a, **k: None)
    assert any(c[-3:] == ["phenix", "mm", "version"] for c in host.calls)
    assert not [c for c in loud if c.endswith("mm version")]


def test_a_board_starts_its_run_log_unless_told_not_to(settings):
    cli._board(settings, "baseline", False)
    assert (settings.work / "baseline" / "burger.log").is_file()
    cli._board(settings, "pybennu", False, log=False)
    assert not (settings.work / "pybennu" / "burger.log").exists()


def test_a_step_without_a_linux_only_flag_runs_the_full_board(settings, monkeypatch):
    """bennu-check has no --linux-only and is not read from the state file."""
    _spy_steps(monkeypatch)
    seen = []
    real = cli._board
    monkeypatch.setattr(cli, "_board", lambda s, n, lo, **k: seen.append(lo) or real(s, n, lo, **k))
    (settings.work / "baseline").mkdir()
    (settings.work / "baseline" / "state.json").write_text('{"linux_only": true}')
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda s, n: {"bennu": {"sha": "c" * 40}})
    assert _step_main(monkeypatch, settings, "bennu-check", "baseline") == 0
    assert seen == [False]


def test_render_offline_renders_the_synced_topology_tree(settings, topologies, monkeypatch):
    res = cli._board(settings, "pybennu", False, log=False)
    rd = settings.work / "pybennu"
    rd.mkdir(exist_ok=True)
    (rd / res.route.topology_dir).symlink_to(topologies / res.route.topology_dir)
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda s, n: cli._synthetic_manifest(res.board))
    cli._render_offline(SimpleNamespace(linux_only=False, route=None), settings, "pybennu")


@pytest.mark.parametrize("live", [True, False])
def test_run_prints_verify_after_the_live_view_stops(monkeypatch, live):
    """Under the live view, verify's table and panel wait until it stopped redrawing."""
    events = []

    @contextlib.contextmanager
    def fake_view(console, steps):
        yield "view" if live else None
        events.append("view stopped")

    def steps(args, s, host, view, show):
        (show or (lambda r: events.append(("direct", r))))("table")
        events.append("steps done")
        return 0

    monkeypatch.setattr(cli, "run_view", fake_view)
    monkeypatch.setattr(cli, "_run_steps", steps)
    monkeypatch.setattr(cli, "out", SimpleNamespace(print=lambda r: events.append(("out", r))))
    assert cli._run_locked(SimpleNamespace(), None, None) == 0
    if live:
        assert events == ["steps done", "view stopped", ("out", "table")]
    else:
        assert events == [("direct", "table"), "steps done", "view stopped"]


def test_verify_shows_its_table_and_panel_through_show(monkeypatch, settings):
    from burger.checks import Row

    monkeypatch.setattr(cli.verify, "verify", lambda *_a: [Row("-", "c", "ok", "", [])])
    monkeypatch.setattr(cli.vcs, "load_manifest", lambda *_a: {})
    monkeypatch.setattr(cli, "summary_panel", lambda *a: "panel")
    monkeypatch.setattr(cli, "results_table", lambda rows: "table")
    monkeypatch.setattr(cli, "out", SimpleNamespace(print=lambda r: pytest.fail(f"printed {r}")))
    shown = []
    res = SimpleNamespace(board=SimpleNamespace(name="baseline"))
    assert cli._verify(res, settings, None, None, None, shown.append) == 0
    assert shown == ["table", "panel"]


def test_check_topologies_prefers_env_then_the_boards_directory(settings, tmp_path, monkeypatch):
    (tmp_path / "local" / "soap").mkdir(parents=True)
    (tmp_path / "env" / "soap").mkdir(parents=True)
    b = dataclasses.replace(
        load_switchboard("bennusoap", settings), topologies=str(tmp_path / "local")
    )
    res = SimpleNamespace(board=b, route=SimpleNamespace(base=None, topology_dir="soap"))
    monkeypatch.delenv("BURGER_TOPOLOGIES", raising=False)
    assert cli._check_topologies(res, tmp_path / "rd", "bennusoap") == tmp_path / "local" / "soap"
    monkeypatch.setenv("BURGER_TOPOLOGIES", str(tmp_path / "env"))
    assert cli._check_topologies(res, tmp_path / "rd", "bennusoap") == tmp_path / "env" / "soap"
