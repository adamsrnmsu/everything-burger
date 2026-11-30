import copy
import dataclasses
import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from burger import render as render_mod
from burger.bennu import bennu_startup
from burger.render import render
from burger.switchboard import all_switchboards, load_switchboard, resolve
from tests.conftest import GOLDEN, MAN, ROOT_SETTINGS, res

STAGE = "/phenix/burger/x"
NAMES = [n for n in (p.stem for p in (Path(__file__).parents[1] / "switchboards").glob("*.yaml"))]
CASES = [
    (n, lo)
    for n in sorted(NAMES)
    for lo in (False, True)
    if (GOLDEN / f"{n}{'.linux' if lo else ''}.topology.json").exists()
]
WHEEL = "pybennu-6.0.0-py3-none-any.whl"


pytestmark = pytest.mark.usefixtures("site_env")


def man_for(board):
    man = copy.deepcopy(MAN)
    if b := board.bennu:
        if "pr" in b:
            man["bennu"]["pr"] = b["pr"]
        elif "prs" in b:
            del man["bennu"]["pr"]
            man["bennu"]["prs"] = {str(n): "d" * 40 for n in b["prs"]}
        else:  # a branch build, e.g. bennu main
            del man["bennu"]["pr"]
            man["bennu"] |= {"branch": b["branch"], "remote": b.get("remote", "upstream")}
        if "pybennu" in b.get("install", ["deb"]):
            man["bennu"]["wheel"] = WHEEL
        if b.get("pip"):
            man["bennu"]["wheels"] = ["loguru-0.7.3-py3-none-any.whl"]
    else:
        man["bennu"] = None
    return man


def build(settings, topologies, name, linux_only, man=None):
    r = res(settings, name, linux_only=linux_only)
    where = None if r.route.base else topologies / r.route.topology_dir
    if where is not None and not where.is_dir():
        # e.g. mitm/ while sceptre-phenix-topologies#31 is unmerged: CI clones main
        pytest.skip(f"{r.route.topology_dir}/ is not in BURGER_TOPOLOGIES")
    man = man or man_for(r.board)
    topo, scen = render(r, copy.deepcopy(man), where, STAGE, settings)
    return r, man, topo, scen


def golden(name, linux_only, kind):
    tag = f"{name}.linux" if linux_only else name
    return json.loads((GOLDEN / f"{tag}.{kind}.json").read_text())


def non_scorch(scen):
    return [a for a in scen["spec"]["apps"] if a["name"] != "scorch"]


def scorch_of(scen):
    return next(a for a in scen["spec"]["apps"] if a["name"] == "scorch")["metadata"]


def hostnames(topo):
    return {n["general"]["hostname"] for n in topo["spec"]["nodes"]}


def test_every_switchboard_has_a_golden_case():
    assert {n for n, _ in CASES} == set(all_switchboards(ROOT_SETTINGS))


@pytest.mark.parametrize("name,linux_only", CASES)
def test_golden_topology(settings, topologies, name, linux_only):
    _, _, topo, _ = build(settings, topologies, name, linux_only)
    want = golden(name, linux_only, "topology")
    assert topo == want


@pytest.mark.parametrize("name,linux_only", CASES)
def test_golden_scenario_apps(settings, topologies, name, linux_only):
    _, _, _, scen = build(settings, topologies, name, linux_only)
    want = non_scorch(golden(name, linux_only, "scenario"))
    assert non_scorch(scen) == want


@pytest.mark.parametrize("name,linux_only", CASES)
def test_golden_scorch_components(settings, topologies, name, linux_only):
    _, _, _, scen = build(settings, topologies, name, linux_only)

    def shape(doc):
        return Counter(
            (c["type"], json.dumps(c["metadata"], sort_keys=True))
            for c in scorch_of(doc)["components"]
            if not c["name"].startswith("health") and c["name"] != "siren-log"
        )

    want = shape(golden(name, linux_only, "scenario"))
    assert shape(scen) == want


@pytest.mark.parametrize("name", sorted(NAMES))
def test_no_dollar_brace_in_scorch(settings, topologies, name):
    _, _, _, scen = build(settings, topologies, name, False)
    assert "${" not in json.dumps(scorch_of(scen))


def test_pybennu_render(settings, topologies):
    man = man_for(load_switchboard("pybennu", settings))
    _, man, topo, scen = build(settings, topologies, "pybennu", False, man)
    nodes = {n["general"]["hostname"]: n for n in topo["spec"]["nodes"]}
    assert set(nodes) == {"power-provider", "rtu-1", "rtu-2", "rtu-3", "rtu-4", "siren"}
    apps = {a["name"]: a for a in scen["spec"]["apps"]}
    assert "mirror" not in apps  # its only host, netmonitor, is dropped
    assert "ignition" not in [h["hostname"] for h in apps["sceptre"]["hosts"]]
    dsts = [i["dst"] for i in nodes["power-provider"]["injections"]]
    assert "/root/loguru-0.7.3-py3-none-any.whl" in dsts and "/root/burger-bennu.deb" in dsts
    assert "/root/loguru-0.7.3-py3-none-any.whl /root/" + WHEEL in bennu_startup(man)
    health = scorch_of(scen)["components"][0]
    pp = next(v for v in health["metadata"]["vms"] if v["hostname"] == "power-provider")
    pip_check = next(c for c in pp["start"] if "Successfully" in c.get("validator", ""))
    for line, ok in (
        ("Successfully installed loguru-0.7.3 pybennu-6.0.0", True),
        ("Successfully installed pybennu-6.0.0", True),
        ("ERROR: no matching wheel", False),
    ):
        out = subprocess.run(
            ["bash", "-c", pip_check["validator"], "-", "pp"],
            input=line,
            text=True,
            capture_output=True,
        )
        assert (out.returncode == 0) is ok, line
    siren = next(v for v in health["metadata"]["vms"] if v["hostname"] == "siren")
    assert not any("pybennu-siren.log" in c["args"] for c in siren["start"])
    comps = scorch_of(scen)["components"]
    extra = next(c for c in comps if c["name"] == "health-siren")
    assert "pybennu-siren.log" in json.dumps(extra["metadata"])
    run = next(r for r in scorch_of(scen)["runs"] if r["name"] == "extras-siren")
    assert run["start"] == ["health-siren"]


def test_site_route_render(settings, monkeypatch, tmp_path):
    (tmp_path / "t.yaml").write_text(
        "apiVersion: phenix.sandia.gov/v1\nkind: Topology\nmetadata: {name: site}\nspec:\n"
        "  nodes:\n  - general: {hostname: pp1}\n"
        "    hardware: {os_type: linux, drives: [{image: p.qc2}]}\n"
        "    network: {interfaces: []}\n"
    )
    (tmp_path / "s.yaml").write_text(
        "apiVersion: phenix.sandia.gov/v2\nkind: Scenario\nmetadata: {name: site}\nspec:\n"
        "  apps:\n  - {name: sceptre, assetDir: /phenix/topologies/site}\n"
        "  - {name: scorch, metadata: {}}\n"
    )
    monkeypatch.setenv("BURGER_SITE_TOPOLOGY", str(tmp_path / "t.yaml"))
    monkeypatch.setenv("BURGER_SITE_SCENARIO", str(tmp_path / "s.yaml"))
    man = {**MAN, "bennu": {"pr": 58, "sha": "c" * 40, "wheel": WHEEL}}
    res = resolve(load_switchboard("rtds", settings), settings)
    topo, scen = render(res, man, None, "/s", settings)
    assert [a["name"] for a in scen["spec"]["apps"]] == ["sceptre", "scorch"]
    assert scen["spec"]["apps"][0]["assetDir"] == "/phenix/topologies/site"
    dsts = [i["dst"] for i in topo["spec"]["nodes"][0]["injections"]]
    assert dsts == [
        "/etc/phenix/startup/00-burger-bennu.sh",
        "/root/" + WHEEL,
        "/root/burger-miniccc",
        "/etc/phenix/startup/01-burger-miniccc.sh",
    ]
    sc = scorch_of(scen)
    assert sc["components"][0]["name"] == "health" and sc["runs"][0]["name"] == "health"
    assert next(c for c in sc["components"] if c["type"] == "rtds")["metadata"]["hostname"] == "pp1"
    assert "pip3 install" in bennu_startup(man) and "dpkg" not in bennu_startup(man)


def test_fifo_renders_one_cc_component(settings, topologies):
    res, _, _, scen = build(settings, topologies, "fifo", False)
    names = [c["name"] for c in scorch_of(scen)["components"] if not c["name"].startswith("health")]
    assert names == ["fifo"]
    assert res.board.bennu["branch"] == "main"  # #66 is merged


def test_miniccc_startup_leaves_a_running_miniccc_alone(tmp_path):

    from burger.render import MINICCC_STARTUP

    lines = MINICCC_STARTUP.splitlines()
    assert lines[2].startswith("exec >>") and lines[3] == "if pgrep -x miniccc >/dev/null; then"
    fake = tmp_path / "bin"
    fake.mkdir()
    for cmd, code in (("pgrep", 0), ("systemctl", 0), ("install", 1), ("modprobe", 1)):
        (fake / cmd).write_text(f"#!/bin/sh\necho {cmd} >> {tmp_path}/ran\nexit {code}\n")
        (fake / cmd).chmod(0o755)
    script = tmp_path / "s.sh"
    script.write_text(MINICCC_STARTUP.replace("/var/log/burger-miniccc.log", str(tmp_path / "log")))
    out = subprocess.run(
        ["/bin/bash", str(script)], env={"PATH": f"{fake}:/usr/bin:/bin"}, check=False
    )
    assert out.returncode == 0
    assert (tmp_path / "ran").read_text() == "pgrep\n"  # nothing was installed or restarted
    assert "leaving the image's own alone" in (tmp_path / "log").read_text()


def test_integrate_relies_on_case_insensitive_mgmt_vlan(settings):
    # the topology names the VLAN mgmt; #199 makes mgmt_tap match MGMT to it
    r = resolve(load_switchboard("integrate", settings), settings)
    tap = next(i for i in r.items if i.name == "mgmt_tap")
    assert tap.config["vlan"] == "MGMT"


def test_iperf_322_injects_static_binary(settings, topologies):
    _, _, topo, _ = build(settings, topologies, "iperf-322", False)
    want = {
        "src": f"{STAGE}/iperf3-3.22",
        "dst": "/usr/local/bin/iperf3-3.22",
        "description": "burger: static iperf3 3.22",
        "permissions": "0755",
    }
    for n in topo["spec"]["nodes"]:
        inj = n.get("injections", [])
        has = [i for i in inj if i["dst"] == want["dst"]]
        assert has == ([want] if n["general"]["hostname"] in ("rtu-1", "rtu-2") else [])
        assert not any("burger-debs" in i["dst"] for i in inj)


def test_bennu_startup_keeps_the_images_swig_endpoint_on_aarch64():
    """The wheel ships an x86-64 _Endpoint.so and removes the image's own: save and restore it."""
    lines = bennu_startup({"bennu": {"wheel": WHEEL}}).splitlines()
    save = next(i for i, ln in enumerate(lines) if "_Endpoint.so.burger" in ln and "uname -m" in ln)
    pip = next(i for i, ln in enumerate(lines) if ln.startswith("pip3 install"))
    restore = next(
        i for i, ln in enumerate(lines) if ln.startswith("[ -f /root/_Endpoint.so.burger")
    )
    assert save < pip < restore


def test_protonuke_startup_runs_the_binary_with_the_apps_env_file():
    assert "EnvironmentFile=/etc/default/protonuke" in render_mod.PROTONUKE_STARTUP
    assert [i["dst"] for i in render_mod.protonuke_injections("/s")] == [
        "/root/burger-protonuke",
        "/etc/phenix/startup/03-burger-protonuke.sh",
    ]


TOPOLOGY = "apiVersion: phenix.sandia.gov/v1\nkind: Topology\nmetadata: {{name: '{name}'}}\nspec:\n"
NODE = (
    "  - general: {{hostname: {host}}}\n"
    "    hardware: {{os_type: linux, drives: [{{image: p.qc2}}]}}\n"
    "    network: {{interfaces: []}}\n"
)


def topology_file(path, name, hosts=(), includes=None, nodes=True):
    """A topology file `name` with one node per host, as a workflow directory holds them."""
    text = TOPOLOGY.format(name=name)
    if includes is not None:
        text += f"  includeTopologies: {json.dumps(includes)}\n"
    if nodes:
        text += "  nodes:" + ("\n" if hosts else " []\n")
        text += "".join(NODE.format(host=h) for h in hosts)
    path.write_text(text)
    return path


def included(path):
    topo = render_mod._load(path)
    render_mod._include(topo, path)
    assert "includeTopologies" not in topo["spec"]
    return [n["general"]["hostname"] for n in topo["spec"]["nodes"]]


def test_include_appends_in_order_after_the_topologys_own_nodes(tmp_path):
    """phēnix's order: own nodes, then each include, an include's own includes with it."""
    top = topology_file(tmp_path / "top.yml", "top", ["a"], ["mid", "leaf.yaml", "sub/far.yml"])
    topology_file(tmp_path / "zz-any-file-name.yml", "mid", ["b"], ["deep"])
    topology_file(tmp_path / "deep.yaml", "deep", ["c"])
    topology_file(tmp_path / "leaf.yaml", "not-its-file-name", ["d"])  # named by its path
    (tmp_path / "sub").mkdir()
    topology_file(tmp_path / "sub" / "far.yml", "far", ["e"])
    (tmp_path / "scenario.yml").write_text("kind: Scenario\nmetadata: {name: mid}\n")
    (tmp_path / "broken.yml").write_text("kind: Topology\n  bad: [\n")  # not one it needs
    assert included(top) == ["a", "b", "c", "d", "e"]


def test_include_of_a_topology_without_nodes(tmp_path):
    top = topology_file(tmp_path / "top.yml", "top", includes=["core"], nodes=False)
    topology_file(tmp_path / "core.yml", "core", ["a"])
    assert included(top) == ["a"]
    assert included(topology_file(tmp_path / "bare.yml", "bare", nodes=False)) == []


def test_include_takes_one_name_as_a_list_of_one_and_skips_hidden_files(tmp_path):
    top = topology_file(tmp_path / "top.yml", "top", ["a"], "core")
    topology_file(tmp_path / "core.yml", "core", ["b"])
    (tmp_path / ".git").mkdir()
    topology_file(tmp_path / ".git" / "core.yml", "core", ["old"])
    topology_file(tmp_path / ".core.yml", "core", ["older"])
    assert included(top) == ["a", "b"]


@pytest.mark.parametrize(
    "files, message",
    [
        ({"top": (["a"], ["gone"])}, "top.yml: included topology 'gone' is neither"),
        ({"top": (["a"], ["one"]), "one": (["a"], None)}, "'one' has hostname 'a' again"),
        (
            {"top": ([], ["one", "two"]), "one": (["a"], None), "two": (["a"], None)},
            "top.yml: included topology 'two' has hostname 'a' again",
        ),
        ({"top": ([], ["one"]), "one": ([], ["top"])}, "one.yml: includeTopologies comes back"),
        ({"top": ([], ["top"])}, "top.yml: includeTopologies comes back to top.yml"),
        (
            {"top": ([], ["core"]), "one": ([], None), "two": ([], None)},
            r"top.yml: included topology 'core' is the metadata.name of one.yml, two.yml",
        ),
    ],
)
def test_include_errors_name_the_file_and_the_cause(tmp_path, files, message):
    for name, (hosts, includes) in files.items():
        stored = "core" if name in ("one", "two") and "'core'" in message else name
        topology_file(tmp_path / f"{name}.yml", stored, hosts, includes)
    with pytest.raises(render_mod.BurgerError, match=message):
        included(tmp_path / "top.yml")


SCENARIO = (
    "apiVersion: phenix.sandia.gov/v2\nkind: Scenario\n"
    "metadata: {{name: {name}, annotations: {{topology: '{topology}'}}}}\nspec:\n  apps:\n"
)
FULL_APPS = (
    "  - name: vrouter\n    assetDir: /a\n    runPeriodically: 5m\n"
    "    metadata: {ipsec: []}\n    hosts:\n    - {hostname: fw, metadata: {rulesets: [r]}}\n"
    "  - {name: soh, fromScenario: elsewhere}\n"
)


def from_scenarios(tmp_path, apps, full_topology="full,lite"):
    lite = tmp_path / "scenario-lite.yml"
    lite.write_text(SCENARIO.format(name="lite", topology="lite") + apps)
    (tmp_path / "any-name.yaml").write_text(
        SCENARIO.format(name="full", topology=full_topology) + FULL_APPS
    )
    topology_file(tmp_path / "topology.yml", "full")  # a Topology of the name is not it
    scen = render_mod._load(lite)
    render_mod._from_scenarios(scen, lite, "lite")
    return scen["spec"]["apps"]


def test_from_scenario_takes_what_phenix_copies_from_the_named_scenarios_app(tmp_path):
    apps = from_scenarios(
        tmp_path,
        "  - {name: ntp, metadata: {own: true}}\n"
        "  - {name: vrouter, fromScenario: full, disabled: true, metadata: {gone: 1}}\n",
    )
    assert apps == [
        {"name": "ntp", "metadata": {"own": True}},
        {
            "name": "vrouter",
            "assetDir": "/a",
            "metadata": {"ipsec": []},
            "hosts": [{"hostname": "fw", "metadata": {"rulesets": ["r"]}}],
            "runPeriodically": "5m",
        },
    ]


@pytest.mark.parametrize(
    "app, topology, message",
    [
        ("{name: vrouter, fromScenario: gone}", "full,lite", "'gone', which is not the metadata"),
        ("{name: vrouter, fromScenario: full}", "full,ci", "is for topology 'full,ci', not 'lite'"),
        ("{name: mirror, fromScenario: full}", "full,lite", "no app named 'mirror' in scenario"),
    ],
)
def test_from_scenario_errors_are_phenixs_own_refusals(tmp_path, app, topology, message):
    with pytest.raises(render_mod.BurgerError, match=message):
        from_scenarios(tmp_path, f"  - {app}\n", topology)


def test_mirror_app_moves_to_the_experiments_bridge():
    scen = {
        "spec": {
            "apps": [
                {"name": "mirror", "metadata": {"version": "v1", "mirrorBridge": "range-br"}},
                {"name": "mirror", "metadata": {"directGRE": {"mirrorBridge": "range-br"}}},
                {"name": "mirror", "metadata": {"mirrorVLAN": "MIRROR"}},  # the app's default
                {"name": "other", "metadata": {"mirrorBridge": "range-br"}},
                {"name": "mirror"},
            ]
        }
    }
    render_mod._mirror_bridge(scen)
    assert [a.get("metadata") for a in scen["spec"]["apps"]] == [
        {"version": "v1", "mirrorBridge": "phenix"},
        {"directGRE": {"mirrorBridge": "phenix"}},
        {"mirrorVLAN": "MIRROR"},
        {"mirrorBridge": "range-br"},
        None,
    ]


def test_brew_lite_and_full_need_no_config_stored_in_phenix(settings):
    """The stand-in has the range's shapes: lite's vrouter is the full scenario's, and the
    full scenario's mirror names the bridge of the range's workflow file."""
    _, _, _, lite = build(settings, None, "brew-lite", False)
    _, _, _, full = build(settings, None, "brew-full", False)
    app = {a["name"]: a for a in full["spec"]["apps"]}
    assert app["mirror"]["metadata"]["mirrorBridge"] == "phenix"
    vrouter = next(a for a in lite["spec"]["apps"] if a["name"] == "vrouter")
    assert vrouter == app["vrouter"] and vrouter["hosts"]
    assert "fromScenario" not in json.dumps([lite, full])


def test_brew_full_is_its_three_included_topologies(settings):
    _, _, topo, scen = build(settings, None, "brew-full", False)
    hosts = [n["general"]["hostname"] for n in topo["spec"]["nodes"]]
    assert len(hosts) == len(set(hosts)) == 44
    # core, then soc, then remote access, as the topology names them
    assert (hosts[0], hosts[36], hosts[37], hosts[40], hosts[41], hosts[43]) == (
        "isp-rtr", "corp-ws", "wazuh", "soc-purple", "dmz-vpn", "vendor-ws",
    )  # fmt: skip
    assert "includeTopologies" not in topo["spec"]
    # the range has its own images and miniccc: burger injects nothing into its VMs
    srcs = [i["src"] for n in topo["spec"]["nodes"] for i in n.get("injections", [])]
    assert srcs and all(s.startswith("/phenix/injects/ebwes-brew-full/") for s in srcs)
    apps = [a["name"] for a in scen["spec"]["apps"]]
    assert apps[:3] == ["startup", "ot-sim", "mirror"] and apps.count("scorch") == 1
    # the range's own SCORCH pipeline is gone; burger's has the board's health checks
    assert [c["name"] for c in scorch_of(scen)["components"]] == ["health", "health-brew-polled"]
    checked = {v["hostname"] for v in scorch_of(scen)["components"][0]["metadata"]["vms"]}
    assert set(hosts) - checked == {"isp-rtr", "util-rtr", "fw-edge", "fw-ot", "soc-analyst"}


def test_branch_name_becomes_the_experiment(settings, monkeypatch, tmp_path):
    """What `phenix workflow apply -b <experiment>` would fill in, in both documents and in
    an included topology, with the injects under the rig's own phēnix directory."""
    cfg = tmp_path / "phenix-configs"
    cfg.mkdir()
    inject = (
        "    injections:\n"
        "    - {{src: '/phenix/injects/${{BRANCH_NAME}}/{0}', dst: '/etc/${{BRANCH_NAME}}/{0}'}}\n"
    )
    hosts = ["sim-ctl", "sim-process", "rio-cellar", "plc-cellar"]
    topology_file(cfg / "topology-ci.yml", "${BRANCH_NAME}", hosts, ["more"])
    with (cfg / "topology-ci.yml").open("a") as f:
        f.write(inject.format("a"))
    topology_file(cfg / "more.yml", "more", ["scada-fuxa"])
    with (cfg / "more.yml").open("a") as f:
        f.write(inject.format("b"))
    (cfg / "scenario-ci.yml").write_text(
        "apiVersion: phenix.sandia.gov/v2\nkind: Scenario\nmetadata: {name: x}\nspec:\n"
        "  apps:\n  - {name: soh, metadata: {note: 'experiment ${BRANCH_NAME}'}}\n"
        "  - {name: ntp, metadata: {keep: '$${BRANCH_NAME} ${OTHER}', dflt: '${BRANCH_NAME:x}'}}\n"
        "  - {name: vrouter, metadata: {at: '/phenix/injects/$${BRANCH_NAME}/f'}}\n"
    )
    monkeypatch.setenv("BURGER_BREW", str(tmp_path))
    settings = dataclasses.replace(settings, phenix_dir="/srv/px")
    _, _, topo, scen = build(settings, None, "brew-ci", False)
    injections = [n["injections"] for n in topo["spec"]["nodes"] if "injections" in n]
    assert injections == [
        [{"src": "/srv/px/injects/ebwes-brew-ci/a", "dst": "/etc/ebwes-brew-ci/a"}],
        [{"src": "/srv/px/injects/ebwes-brew-ci/b", "dst": "/etc/ebwes-brew-ci/b"}],
    ]
    assert scen["spec"]["apps"][0]["metadata"]["note"] == "experiment ebwes-brew-ci"
    # the escape stays text, other workflow variables are left alone
    assert scen["spec"]["apps"][1]["metadata"] == {
        "keep": "${BRANCH_NAME} ${OTHER}",
        "dflt": "ebwes-brew-ci",
    }
    assert scen["spec"]["apps"][2]["metadata"] == {"at": "/phenix/injects/${BRANCH_NAME}/f"}
    assert "BRANCH_NAME" not in json.dumps(topo)


def test_a_base_route_without_injects_goes_to_phenix_as_it_is(settings, monkeypatch, tmp_path):
    """The site route's includes name configs stored in phēnix, and its text is its own."""
    text = TOPOLOGY.format(name="site") + "  includeTopologies: [shared-services]\n  nodes:\n"
    (tmp_path / "t.yaml").write_text(text + NODE.format(host="pp1"))
    (tmp_path / "s.yaml").write_text(
        "apiVersion: phenix.sandia.gov/v2\nkind: Scenario\nmetadata: {name: site}\nspec:\n"
        "  apps:\n  - {name: vrouter, fromScenario: stored}\n"
        "  - {name: mirror, metadata: {mirrorBridge: site-br, note: '${BRANCH_NAME}'}}\n"
    )
    monkeypatch.setenv("BURGER_SITE_TOPOLOGY", str(tmp_path / "t.yaml"))
    monkeypatch.setenv("BURGER_SITE_SCENARIO", str(tmp_path / "s.yaml"))
    man = {**MAN, "bennu": {"pr": 58, "sha": "c" * 40, "wheel": WHEEL}}
    res = resolve(load_switchboard("rtds", settings), settings)
    topo, scen = render(res, man, None, "/s", settings)
    assert topo["spec"]["includeTopologies"] == ["shared-services"]
    assert scen["spec"]["apps"][:2] == [
        {"name": "vrouter", "fromScenario": "stored"},
        {"name": "mirror", "metadata": {"mirrorBridge": "site-br", "note": "${BRANCH_NAME}"}},
    ]


def test_arm64_base_maps_base_nodes(settings):
    """brew-ci on brew-ci-arm64: the range's own nodes get the arm64 hardware and images."""
    r = res(settings, "brew-ci", route_name="brew-ci-arm64")
    topo, _ = render(r, copy.deepcopy(man_for(r.board)), None, STAGE, settings)
    nodes = topo["spec"]["nodes"]
    assert {n["general"]["hostname"] for n in nodes} >= {"sim-ctl", "plc-cellar", "scada-fuxa"}
    for n in nodes:
        assert n["hardware"]["cpu"] == "host"
        assert n["advanced"]["machine"] == "virt"
        for d in n["hardware"]["drives"]:
            assert d["image"].endswith("-arm64.qc2")
            assert (d["interface"], d["inject_partition"]) == ("virtio", 2)
