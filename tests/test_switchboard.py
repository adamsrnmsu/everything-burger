import dataclasses

import pytest
import yaml

from burger.config import BurgerError
from burger.switchboard import (
    all_switchboards,
    load_switchboard,
    parse_flag,
    pinned_label,
    resolve,
    with_flag,
)
from tests.conftest import res


def board(settings, name, **kw):
    return dataclasses.replace(load_switchboard(name, settings), **kw)


def test_resolve_rejects_unsupported_route(settings):
    b = board(settings, "baseline", items={"providerdata": True})
    with pytest.raises(BurgerError) as e:
        resolve(b, settings)
    assert "supports" in str(e.value)
    assert "waterway" in str(e.value)


def test_resolve_reports_all_unset_env(settings, monkeypatch):
    for v in ("BURGER_VM_PASSWORD", "BURGER_SITE_TOPOLOGY", "BURGER_SITE_SCENARIO"):
        monkeypatch.delenv(v, raising=False)
    with pytest.raises(BurgerError) as e:
        resolve(load_switchboard("ssh", settings), settings)
    assert "BURGER_VM_PASSWORD" in str(e.value)
    with pytest.raises(BurgerError) as e:
        resolve(load_switchboard("rtds", settings), settings)
    assert "BURGER_SITE_TOPOLOGY" in str(e.value)
    assert "BURGER_SITE_SCENARIO" in str(e.value)


@pytest.mark.usefixtures("site_env")
def test_resolve_missing_pr(settings):
    with pytest.raises(BurgerError, match="#166"):
        resolve(board(settings, "rtds", apps_prs=[225]), settings)


def test_switchboard_unknown_route(settings, tmp_path):
    (tmp_path / "switchboards").mkdir()
    (tmp_path / "switchboards" / "bad.yaml").write_text("route: waterwy\n")
    with pytest.raises(BurgerError) as e:
        load_switchboard("bad", dataclasses.replace(settings, root=tmp_path))
    assert "bad.yaml" in str(e.value)
    assert "waterwy" in str(e.value)


def test_linux_only_skips_windows_items(settings):
    b = load_switchboard("baseline", settings)
    assert "modbus-polled" in [i.name for i in resolve(b, settings).items]
    assert "modbus-polled" not in [i.name for i in resolve(b, settings, linux_only=True).items]


@pytest.mark.usefixtures("vm_password")
def test_required_app_follows_its_requirer(settings):
    r = resolve(load_switchboard("ssh", settings), settings)
    assert [i.name for i in r.items][:3] == ["ssh-password", "ssh", "mgmt_tap"]
    assert r.requires.env == ["BURGER_VM_PASSWORD"]


def test_requires_aggregate(settings):
    r = resolve(load_switchboard("iperf", settings), settings)
    assert r.requires.iperf_static == "3.15"
    assert r.requires.iperf_nodes == ["rtu-1", "rtu-2"]
    assert resolve(load_switchboard("harden", settings), settings).requires.monitor
    pn = resolve(load_switchboard("protonuke", settings), settings, route_name="waterway")
    assert pn.requires.protonuke_nodes == ["rtu-1", "rtu-2"]
    # ignition_server carries the gateway image when an item names one
    assert resolve(load_switchboard("ignition", settings), settings).requires.ignition_server == (
        "ignition83-commissioned-arm64.qc2"
    )


def test_experiment_name_too_long(settings):
    with pytest.raises(BurgerError, match="experiment name"):
        resolve(board(settings, "baseline", exp="ebwes-" + "x" * 10), settings)


@pytest.mark.usefixtures("site_env")
def test_every_switchboard_resolves(settings):
    names = all_switchboards(settings)
    assert len(names) == 58
    for name in names:
        resolve(load_switchboard(name, settings), settings)


def test_override_for_unknown_item(settings):
    for items in ({"disruption": False}, {}):
        b = board(settings, "baseline", items=items, overrides={"disruption": {"config": {}}})
        with pytest.raises(BurgerError) as e:
            resolve(b, settings)
        assert "baseline.yaml" in str(e.value)
        assert "overrides.disruption" in str(e.value)


@pytest.mark.parametrize("body", ["items: [pcap]\n", "apps: [158]\n", "overrides: [x]\n"])
def test_switchboard_shapes(settings, tmp_path, body):
    (tmp_path / "switchboards").mkdir()
    (tmp_path / "switchboards" / "zz.yaml").write_text("route: waterway\n" + body)
    with pytest.raises(BurgerError, match=r"zz\.yaml: \w+ must be a mapping"):
        load_switchboard("zz", dataclasses.replace(settings, root=tmp_path))


def test_keep_must_be_a_bool(settings, tmp_path):
    (tmp_path / "switchboards").mkdir()
    (tmp_path / "switchboards" / "zz.yaml").write_text("route: waterway\nkeep: yes please\n")
    with pytest.raises(BurgerError, match=r"zz\.yaml: keep must be true or false"):
        load_switchboard("zz", dataclasses.replace(settings, root=tmp_path))


def test_bennusoap_keeps_ignition_and_stays_up(settings):
    b = load_switchboard("bennusoap", settings)
    assert b.keep and len(b.exp) <= 15
    assert not load_switchboard("pybennu", settings).keep
    assert "ignition" in resolve(b, settings).requires.keep_nodes


@pytest.mark.parametrize("val", ["", 3, ["/phenix/topologies"]])
def test_topologies_must_be_a_path(settings, tmp_path, val):
    (tmp_path / "switchboards").mkdir()
    doc = yaml.safe_dump({"route": "waterway", "topologies": val})
    (tmp_path / "switchboards" / "zz.yaml").write_text(doc)
    with pytest.raises(BurgerError, match=r"zz\.yaml: topologies must be a directory path"):
        load_switchboard("zz", dataclasses.replace(settings, root=tmp_path))


@pytest.mark.usefixtures("site_env")
def test_topologies_needs_a_route_with_a_topology_directory(settings):
    b = board(settings, "baseline", topologies="/phenix/topologies")
    with pytest.raises(BurgerError, match="route 'site' brings its own topology files"):
        resolve(b, settings, route_name="site")


def test_bennusoap_uses_the_local_topologies(settings):
    assert load_switchboard("bennusoap", settings).topologies == "/phenix/topologies"
    assert load_switchboard("pybennu", settings).topologies is None


def test_harden_tcpdump_counts_gre(settings):
    res = resolve(load_switchboard("harden", settings), settings)
    tcpdump = next(i for i in res.items if i.name == "tcpdump")
    spec = next(v["pcap"] for v in tcpdump.verify if "pcap" in v)
    assert spec["tcp_port"] == 502 and spec["ip_proto"] == 47
    assert [next(iter(v)) for v in tcpdump.verify] == ["files", "pcap"]


def test_elastic_board_expects_192_error_and_adds_mgmt_tap(settings):
    r = res(settings, "elastic")
    items = {i.name: i for i in r.items}
    assert items["elastic-empty"].expect_error == "returned no cluster info"
    assert "mgmt_tap" in items  # elastic-empty requires it: the host reaches the stub over MGMT
    assert r.board.apps_prs == []  # #177 and #192 are on main


def test_pcap_alias_is_validated_but_not_run(settings):
    r = res(settings, "main")
    assert "pcap-alias" in [i.name for i in r.validate_only]
    assert "pcap-alias" not in [i.name for i in r.items]
    new = next(i for i in r.items if i.name == "pcap")
    assert new.config["convert_to_json"] is True and "convertToJSON" not in new.config


def write_board(settings, tmp_path, body):
    (tmp_path / "switchboards").mkdir(exist_ok=True)
    (tmp_path / "switchboards" / "t.yaml").write_text(f"route: waterway\n{body}")
    return dataclasses.replace(settings, root=tmp_path)


def test_apps_branch_defaults_to_fork_and_records_contains(settings, tmp_path):
    s = write_board(settings, tmp_path, "apps: {branch: integration, contains: [159, 161]}\n")
    b = load_switchboard("t", s)
    assert b.apps_branch == {"branch": "integration", "remote": "fork"}
    assert b.apps_prs == [159, 161]


def test_bennu_branch_defaults_to_upstream(settings, tmp_path):
    s = write_board(settings, tmp_path, "bennu: {branch: main, install: [deb]}\n")
    assert load_switchboard("t", s).bennu == {
        "branch": "main",
        "remote": "upstream",
        "install": ["deb"],
    }


@pytest.mark.parametrize(
    "body, msg",
    [
        ("apps: {prs: [1], branch: x}\n", "'prs' or 'branch'"),
        ("bennu: {pr: 1, branch: x}\n", "'pr' or 'prs' or 'branch'"),
        ("bennu: {pr: 1, prs: [2]}\n", "'pr' or 'prs' or 'branch'"),
        ("bennu: {prs: [1], branch: x}\n", "'pr' or 'prs' or 'branch'"),
        ("bennu: {prs: []}\n", "bennu.prs must not be empty"),
        ("bennu: {prs: ['1']}\n", "bennu.prs must be a list of integers"),
        ("services: [no-such-script]\n", "no script rig/no-such-script.sh"),
        ("services: groundtruth-es\n", "services must be a list"),
        ("apps: {prs: [1], remote: fork}\n", "apps.remote needs 'branch'"),
        ("apps: {prs: [1], contains: [2]}\n", "apps.contains needs 'branch'"),
        ("apps: {branch: x, remote: origin}\n", "fork or upstream"),
        ("apps: {prs: [one]}\n", "apps.prs must be a list of integers"),
        ("apps: {prs: 5}\n", "apps.prs must be a list of integers"),
        ("apps: {branch: x, contains: ['1']}\n", "apps.contains must be a list of integers"),
        ("bennu: {pr: '58'}\n", "bennu.pr must be an integer"),
        ("bennu: {pr: true}\n", "bennu.pr must be an integer"),
        ("apps: {pr: [1]}\n", "unknown apps field 'pr'"),
        ("bennu: {prs: 1}\n", "bennu.prs must be a list of integers"),
        ("bennu: {install: [deb]}\n", "needs 'pr', 'prs' or 'branch'"),
        ("apps: {branch: 5}\n", "branch must be a branch name"),
        ("bennu: {remote: fork, pr: 1}\n", "bennu.remote needs 'branch'"),
        ("bennu: {contains: [1], pr: 1}\n", "unknown bennu field 'contains'"),
        ("bennu: {pr: 1, contains: [2]}\n", "unknown bennu field 'contains'"),
        ("bennu: [main]\n", "bennu must be a mapping"),
        ("bennu: {branch: main, remote: origin}\n", "fork or upstream"),
        ("bennu: {branch: 'a b'}\n", "branch must be a branch name"),
        ("apps: {branch: 'a:b'}\n", "branch must be a branch name"),
        ("apps: {branch: 'a..b'}\n", "branch must be a branch name"),
        ("apps: {branch: '-x'}\n", "branch must be a branch name"),
        ("apps: {branch: 'a/'}\n", "branch must be a branch name"),
        ("apps: {branch: 'x.lock'}\n", "branch must be a branch name"),
    ],
)
def test_bad_sources_are_burger_errors(settings, tmp_path, body, msg):
    with pytest.raises(BurgerError, match=msg):
        load_switchboard("t", write_board(settings, tmp_path, body))


@pytest.mark.usefixtures("site_env")
def test_requires_apps_prs_resolve_against_contains(settings):
    ok = board(settings, "rtds", apps_prs=[166], apps_branch={"branch": "b", "remote": "fork"})
    assert resolve(ok, settings).board.apps_branch
    with pytest.raises(BurgerError, match="#166"):
        resolve(board(settings, "rtds", apps_prs=[], apps_branch=ok.apps_branch), settings)


def test_branch_names_with_slashes_and_dots_are_fine(settings, tmp_path):
    s = write_board(settings, tmp_path, "apps: {branch: feat/x-1.2_a}\n")
    assert load_switchboard("t", s).apps_branch["branch"] == "feat/x-1.2_a"


@pytest.mark.usefixtures("site_env")
def test_requires_message_names_prs_or_contains(settings):
    with pytest.raises(BurgerError, match=r"apps prs$"):
        resolve(board(settings, "rtds", apps_prs=[]), settings)
    b = board(settings, "rtds", apps_prs=[], apps_branch={"branch": "b", "remote": "fork"})
    with pytest.raises(BurgerError, match="apps contains"):
        resolve(b, settings)


def test_iperf_322_requires_and_config(settings):
    r = resolve(load_switchboard("iperf-322", settings), settings)
    assert r.requires.iperf_static == "3.22"
    assert r.requires.iperf_nodes == ["rtu-1", "rtu-2"]
    assert r.requires.debs_packages == []
    cfg = next(i for i in r.items if i.name == "iperf-322").config
    assert cfg["iperf_version"] == "3.22"
    assert cfg["iperf_paths"] == {"linux": "/usr/local/bin/iperf3-3.22"}
    assert resolve(load_switchboard("iperf", settings), settings).requires.iperf_static == "3.15"


def test_pip_env_reaches_the_gt_board(settings):
    b = load_switchboard("gt", settings)
    assert b.bennu["pip_env"]["ZMQ_DRAFT_API"] == "1" and "pyzmq==27.2.0" in b.bennu["pip"]


def test_gt_boards_merge_bennu_prs_and_start_elasticsearch(settings):
    gt = load_switchboard("gt", settings)
    assert gt.bennu["prs"] == [84, 85, 86, 87, 88, 89] and "branch" not in gt.bennu
    assert load_switchboard("gt-84-86", settings).bennu["prs"] == [84, 85, 86]
    assert load_switchboard("gt-es8", settings).bennu["prs"] == [85]
    for n in ("gt", "gt-84-86", "gt-es8", "gt-stock"):
        assert load_switchboard(n, settings).services == ["groundtruth-es"]


def test_minimega_pr_and_branch_parse(settings, tmp_path):
    s = write_board(settings, tmp_path, "minimega: {pr: 1782}\n")
    assert load_switchboard("t", s).minimega == {"pr": 1782}
    s = write_board(settings, tmp_path, "minimega: {branch: foo}\n")
    assert load_switchboard("t", s).minimega == {"branch": "foo", "remote": "fork"}
    assert load_switchboard("baseline", settings).minimega is None


@pytest.mark.parametrize(
    "body, msg",
    [
        ("minimega: {pr: x}\n", "minimega.pr must be an integer"),
        ("minimega: {pr: 1, branch: a}\n", "not both"),
        ("minimega: {prs: [1]}\n", "unknown minimega field 'prs'"),
        ("minimega: {}\n", "minimega needs 'pr' or 'branch'"),
        ("minimega: [1782]\n", "minimega must be a mapping"),
        ("minimega: {branch: a, remote: origin}\n", "fork or upstream"),
    ],
)
def test_minimega_errors(settings, tmp_path, body, msg):
    with pytest.raises(BurgerError, match=msg):
        load_switchboard("t", write_board(settings, tmp_path, body))


def test_phenix_key_mirrors_minimega(settings, tmp_path):
    s = write_board(settings, tmp_path, "phenix: {pr: 576}\n")
    assert load_switchboard("t", s).phenix == {"pr": 576}
    s = write_board(settings, tmp_path, "phenix: {branch: foo}\n")
    assert load_switchboard("t", s).phenix == {"branch": "foo", "remote": "fork"}
    assert load_switchboard("baseline", settings).phenix is None
    for body, msg in [
        ("phenix: {pr: x}\n", "phenix.pr must be an integer"),
        ("phenix: {}\n", "phenix needs 'pr' or 'branch'"),
    ]:
        with pytest.raises(BurgerError, match=msg):
            load_switchboard("t", write_board(settings, tmp_path, body))


def test_phenix_flag_overrides_the_boards(settings, tmp_path):
    b = load_switchboard("t", write_board(settings, tmp_path, "phenix: {pr: 1}\n"))
    new = with_flag(b, "phenix", "pr:576")
    assert (new.phenix, new.phenix_from) == ({"pr": 576}, "flag")
    assert b.phenix == {"pr": 1} and new.minimega is None
    with pytest.raises(BurgerError, match="--phenix takes"):
        with_flag(b, "phenix", "tag:v1")


@pytest.mark.parametrize(
    "flag, spec",
    [
        ("pr:1782", {"pr": 1782}),
        ("branch:foo", {"branch": "foo", "remote": "fork"}),
        ("branch:foo@fork", {"branch": "foo", "remote": "fork"}),
        ("branch:a/b@upstream", {"branch": "a/b", "remote": "upstream"}),
    ],
)
def test_parse_flag(flag, spec):
    assert parse_flag("minimega", flag) == spec


@pytest.mark.parametrize(
    "bad", ["1782", "pr:", "pr:x", "pr:-1", "branch:", "branch:a@nope", "branch:a b", "tag:v1"]
)
def test_parse_minimega_flag_rejects(bad):
    with pytest.raises(BurgerError, match=r"pr:N or branch:NAME\[@fork\|@upstream\]"):
        parse_flag("minimega", bad)


def test_flag_overrides_board_with_warning(settings, tmp_path):
    from loguru import logger

    got = []
    hid = logger.add(lambda m: got.append((m.record["level"].name, m.record["message"])), level=0)
    try:
        b = load_switchboard("t", write_board(settings, tmp_path, "minimega: {branch: foo}\n"))
        assert with_flag(b, "minimega", None) is b and b.minimega_from == "board"
        new = with_flag(b, "minimega", "pr:1782")
        plain = with_flag(load_switchboard("baseline", settings), "minimega", "pr:1782")
    finally:
        logger.remove(hid)
    assert new.minimega == {"pr": 1782} and new.minimega_from == "flag"
    assert b.minimega == {"branch": "foo", "remote": "fork"}  # the board itself is untouched
    assert got == [
        ("WARNING", "--minimega pr:1782 overrides switchboard 't' minimega branch:foo (fork)")
    ]
    assert plain.minimega == {"pr": 1782}  # no board value: nothing to warn about


def test_pinned_label():
    assert pinned_label({"pr": 1782}) == "#1782"
    assert pinned_label({"branch": "foo", "remote": "fork"}) == "fork/foo"


@pytest.mark.parametrize(
    "body, msg",
    [
        ("probes: pcap\n", "probes must be a list of probe names"),
        ("probes: [1]\n", "probes must be a list of probe names"),
        ("probes: [nope]\n", "unknown probe 'nope'"),
        ("items: {pcap: yes please}\n", "items.pcap must be on or off"),
        ("items: {pcap: 1}\n", "items.pcap must be on or off"),
        ("fdlogs: [fail_on]\n", "fdlogs must be a mapping with keys"),
        ("fdlogs: {nope: 1}\n", "fdlogs must be a mapping with keys"),
        ("fdlogs: {fail_on: boom}\n", "fdlogs.fail_on must be one of crash, error, none"),
        ("services: [a b]\n", "services: no script rig/a b.sh"),
        ("services: [1]\n", "services must be a list of script names"),
    ],
)
def test_bad_board_fields_are_burger_errors(settings, tmp_path, body, msg):
    with pytest.raises(BurgerError, match=msg) as e:
        load_switchboard("t", write_board(settings, tmp_path, body))
    assert "t.yaml" in str(e.value)


def test_board_without_route_and_unknown_board(settings, tmp_path):
    (tmp_path / "switchboards").mkdir()
    (tmp_path / "switchboards" / "t.yaml").write_text("about: x\n")
    s = dataclasses.replace(settings, root=tmp_path)
    with pytest.raises(BurgerError, match=r"t\.yaml: missing field 'route'"):
        load_switchboard("t", s)
    with pytest.raises(BurgerError, match=r"no switchboard 'u' \(known: t\)"):
        load_switchboard("u", s)


def test_board_fields_are_loaded(settings, tmp_path):
    (tmp_path / "rig").mkdir()
    (tmp_path / "rig" / "svc.sh").write_text("")
    body = "about: ' hi '\nservices: [svc]\nfdlogs: {fail_on: crash, repeat: 3}\n"
    body += "probes: [mm-bindings]\nlinux_only: true\nruns: [{a: 1}]\nitems: {pcap: true}\n"
    body += "overrides: {pcap: {about: z}}\n"
    b = load_switchboard("t", write_board(settings, tmp_path, body))
    assert (b.about, b.services, b.probes, b.linux_only) == ("hi", ["svc"], ["mm-bindings"], True)
    assert b.fdlogs == {"fail_on": "crash", "repeat": 3}
    assert (b.exp, b.runs, b.items, b.overrides) == (
        "ebwes-t",
        [{"a": 1}],
        {"pcap": True},
        {"pcap": {"about": "z"}},
    )
    assert load_switchboard("t", write_board(settings, tmp_path, "")).fdlogs is None
