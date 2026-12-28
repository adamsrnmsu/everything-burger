import argparse
import json
import subprocess
from datetime import datetime, timezone

import pytest

from burger import clean, cli
from burger.config import BurgerError
from burger.site import Site
from tests.fakes import StrictHost

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
OLD, KEPT = "a" * 12, "b" * 12
PRUNE = "docker builder prune --force --filter until=168h"


def done(out="", rc=0, err=""):
    return subprocess.CompletedProcess([], rc, out, err)


class Docker(StrictHost):
    """The docker CLI over a set of images: {tag: id}, dangling ids, and containers {id: image}."""

    def __init__(self, settings, tags=(), dangling=(), containers=None, cache=(), site=None):
        super().__init__({}, settings, site)
        self.tags = {t: f"sha256:{t}" for t in tags}
        self.containers = containers or {}
        self.responses = {
            "docker image ls --no-trunc --filter": done("".join(f"{i}\t2GB\n" for i in dangling)),
            "docker image ls --no-trunc --format": done(
                "".join(f"{t}\t{i}\t1GB\n" for t, i in self.tags.items())
            ),
            "docker ps -aq": done("".join(f"{c}\n" for c in self.containers)),
            "docker inspect": done(
                "".join(f"{self.tags.get(i, i)} {i}\n" for i in self.containers.values())
            ),
            "docker system df": done(json.dumps(list(cache))),
            "docker builder prune": done("ID  RECLAIMABLE\nTotal:\t3GB\n"),
        }

    @property
    def removed(self):
        return [c[3] for c in self.calls if c[:3] == ["docker", "image", "rm"]]

    @property
    def ran(self):
        return [" ".join(c) for c in self.calls]


def synced(settings, board, **man):
    d = settings.work / board
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps(man))


def run(host, dry=False):
    said = []
    return clean.clean(host, host.s, dry, said.append, NOW), said


def test_removes_every_kind_of_image_burger_builds(settings):
    ours = [
        f"burger/minimega:{OLD}",
        f"burger/minimega:{OLD}-0123abcd",
        f"burger/minimega-base:{OLD}",
        f"burger/phenix:{OLD}-{KEPT}",
        f"burger/phenix:{OLD}-stock",
    ]
    host = Docker(settings, ours)
    assert run(host)[0] == 0
    assert host.removed == ours


def test_never_touches_images_burger_did_not_build(settings):
    host = Docker(
        settings,
        [
            "phenix:arm64",
            "minimega:arm64",
            "minimega:arm64-kvm",
            "phenix:arm64-pre-20261201",
            "burger/minimega:mine",  # tagged by hand, not one of burger's tags
            f"burger/other:{OLD}",
            f"burger/minimega:{OLD}-pre-20261201",
            f"registry.site/burger/minimega:{OLD}",
            f"otherburger/minimega:{OLD}",
            f"burger-sitex/ubuntu_22.04:{OLD}",
            "burger-bennu-build:22.04",  # fixed tags: the next build reuses them
            "burger-bennu-build:22.04-arm64-robust-0a1b2c3d",
            "bennu-verify:22.04-lint",
            "golang:1.24",
        ],
    )
    run(host)
    assert host.removed == []


def test_keeps_images_a_container_uses_running_or_stopped(settings):
    a, b = f"burger/minimega:{OLD}", f"burger/phenix:{OLD}-stock"
    host = Docker(settings, [a, b], containers={"c1": a})
    _, said = run(host)
    assert host.removed == [b]
    assert f"keep {a}: a container uses it" in said
    assert "docker ps -aq --no-trunc" in host.ran  # -a: a stopped container counts


def test_keeps_a_tag_whose_image_a_container_uses_under_another_name(settings):
    a = f"burger/minimega:{OLD}"
    host = Docker(settings, [a], containers={"c1": f"sha256:{a}"})
    run(host)
    assert host.removed == []


def test_keeps_the_images_of_each_boards_last_sync(settings):
    synced(settings, "x", minimega={"sha": KEPT + "f" * 28}, phenix=None)
    synced(settings, "y", phenix={"sha": "c" * 40})
    keep = [
        f"burger/minimega:{KEPT}-0123abcd",
        f"burger/minimega-base:{KEPT}",
        f"burger/phenix:{'c' * 12}-stock",
    ]
    host = Docker(settings, [*keep, f"burger/minimega:{OLD}", f"burger/phenix:{KEPT}-stock"])
    _, said = run(host)
    assert host.removed == [f"burger/minimega:{OLD}", f"burger/phenix:{KEPT}-stock"]
    assert f"keep {keep[0]}: a synced switchboard needs it" in said


def test_an_unreadable_manifest_stops_before_anything_is_removed(settings):
    (settings.work / "x").mkdir()
    (settings.work / "x" / "manifest.json").write_text('{"minimega": ')
    host = Docker(settings, [f"burger/minimega:{OLD}"])
    with pytest.raises(BurgerError, match=r"x/manifest\.json"):
        run(host)
    assert host.removed == [] and PRUNE not in host.ran


def test_site_images_go_only_when_the_site_file_has_moved_on(settings, tmp_path):
    site = Site(tmp_path / "site.yaml", {"http": "http://p:1"}, (), {}, "")
    now, old = f"burger-site/ubuntu_22.04:{site.tag()}", f"burger-site/ubuntu_22.04:{OLD}"
    host = Docker(settings, [now, old], site=site)
    run(host)
    assert host.removed == [old]
    without = Docker(settings, [now, old])  # no site file: burger cannot tell which is current
    run(without)
    assert without.removed == []


def test_removes_dangling_images_that_carry_burgers_label_by_id(settings):
    host = Docker(settings, dangling=["sha256:d1", "sha256:d2"], containers={"c": "sha256:d2"})
    run(host)
    assert host.removed == ["sha256:d1"]
    ls = next(c for c in host.ran if "dangling=true" in c)
    assert "--filter label=burger.built" in ls


def test_build_cache_prune_is_bounded_by_last_use(settings):
    host = Docker(settings)
    _, said = run(host)
    assert PRUNE in host.ran  # no --all, never without the until filter
    assert "build cache unused for 168h: freed 3GB" in said


def test_nothing_is_ever_forced(settings):
    host = Docker(settings, [f"burger/minimega:{OLD}"], dangling=["sha256:d1"])
    run(host)
    assert len(host.removed) == 2
    assert not any("-f" in c or "--force" in c for c in host.calls if c[1] == "image")


def test_an_image_docker_refuses_to_remove_is_reported_and_the_rest_still_go(settings):
    a, b = f"burger/minimega:{OLD}", f"burger/phenix:{OLD}-stock"
    host = Docker(settings, [a, b])
    host.responses = {f"docker image rm {a}": done(rc=1, err="conflict: busy\n"), **host.responses}
    code, said = run(host)
    assert code == 1
    assert host.removed == [a, b]
    assert f"could not remove {a}: conflict: busy" in said
    assert PRUNE in host.ran


def test_a_failed_prune_is_reported(settings):
    host = Docker(settings)
    host.responses["docker builder prune"] = done(rc=1, err="a prune operation is already running")
    code, said = run(host)
    assert code == 1
    assert "could not prune the build cache: a prune operation is already running" in said


def record(what, used, **over):
    base = {"InUse": "false", "Shared": "false", "CacheType": "regular", "Size": "5MB"}
    return {**base, "Description": what, "LastUsedAt": used, **over}


def test_dry_run_lists_images_and_cache_and_changes_nothing(settings):
    stale = "2026-12-13 11:59:59.5 +0000 UTC"
    cache = [
        record("RUN make old", stale),
        record("RUN make fresh", "2026-12-13 12:00:01.5 +0000 UTC"),
        record("RUN make busy", stale, InUse="true"),
        record("RUN make shared", stale, Shared="true"),
        record("frontend image", stale, CacheType="frontend"),
        record("internal", stale, CacheType="internal"),
    ]
    host = Docker(settings, [f"burger/minimega:{OLD}"], dangling=["sha256:d1"], cache=cache)
    code, said = run(host, dry=True)
    assert code == 0
    assert host.removed == [] and not any("prune" in c for c in host.ran)
    assert said == [
        f"would remove burger/minimega:{OLD} (1GB)",
        "would remove sha256:d1 (2GB)",
        "would prune 1 build cache records, of any project, unused for 168h",
        "  5MB  last used 2026-12-13  RUN make old",
    ]


# --- the command, and down ---


def test_the_clean_command_passes_dry_run_and_returns_the_code(settings, monkeypatch):
    seen = []
    monkeypatch.setattr(cli.clean, "clean", lambda host, s, dry, say: seen.append(dry) or 1)
    for argv in (["clean"], ["clean", "--dry-run"]):
        args = cli._parser().parse_args(argv)
        assert args.fn(args, settings, None) == 1
    assert seen == [False, True]


def down(settings, host):
    return cli._one(argparse.Namespace(cmd="down"), settings, host, "baseline")


def test_down_cleans_after_stock_is_back(settings, monkeypatch):
    host = Docker(settings, [f"burger/phenix:{OLD}-stock"])
    monkeypatch.setattr(cli.phenix, "restore", lambda host, s: host.run(["restored"]))
    assert down(settings, host) == 0
    assert host.removed == [f"burger/phenix:{OLD}-stock"]
    assert host.ran.index("restored") < host.ran.index(f"docker image rm burger/phenix:{OLD}-stock")


def test_a_failed_clean_does_not_fail_down(settings):
    host = Docker(settings)
    host.responses["docker image ls --no-trunc --format"] = done(rc=1)
    assert down(settings, host) == 0
