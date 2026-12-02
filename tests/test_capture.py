import json
import subprocess

import pytest

from burger import capture, experiment, verify
from burger.vcs import board_dir
from tests.conftest import res
from tests.fakes import FakeHost

# as phēnix main prints it: the path after "into" is empty
STARTED = "Started experiment capture c-7 of ebwes-ww-values into \n"


def ok(out="", err=""):
    return subprocess.CompletedProcess([], 0, out, err)


def ww(settings):
    return res(settings, "ww-values", linux_only=True)


def item(r):
    return next(i for i in r.items if i.kind == "capture")


def test_start_asks_phenix_for_the_items_vlans_and_filter(settings):
    r = ww(settings)
    host = FakeHost({"docker exec phenix phenix experiment capture start": ok(STARTED)}, settings)
    assert capture.start(host, settings, r) == {"bennu-capture": "c-7"}
    file = f"{settings.phenix_dir}/images/ebwes-ww-values/files/burger-bennu-capture.pcapng"
    assert host.calls[0][3:] == ["rm", "-f", file]  # phēnix refuses a name already taken
    assert host.calls[-1][3:] == [
        *("phenix", "experiment", "capture", "start", "ebwes-ww-values"),
        *("--name", "burger-bennu-capture", "--vlan", "ICS", "--filter", "tcp port 20000"),
    ]


def test_start_without_vlans_or_filter_captures_everything():
    it = type("I", (), {"name": "x", "config": {}})()
    assert capture._start_args("e", it) == [
        *("experiment", "capture", "start", "e", "--name", "burger-x")
    ]


@pytest.mark.parametrize(
    "got",
    [
        subprocess.CompletedProcess(
            [], 1, "", "Unable to start: minimega 3.3.0 is older than 3.4.0"
        ),
        ok("something else\n"),
    ],
)
def test_a_refused_start_is_kept_for_verify(settings, got):
    r = ww(settings)
    stale = capture.out_dir(board_dir(settings, r.board.name), item(r))
    stale.mkdir(parents=True)
    (stale / "old.pcapng").write_bytes(b"x")  # an earlier run's file must not pass the checks
    host = FakeHost({"docker exec phenix phenix experiment capture": got}, settings)
    assert capture.start(host, settings, r) == {}
    assert [p.name for p in stale.iterdir()] == [capture.ERROR]
    assert (stale / capture.ERROR).read_text().startswith("did not start: ")
    assert f"{got.stdout} {got.stderr}".split()[-1] in (stale / capture.ERROR).read_text()


def test_stop_stops_and_copies_the_file_back(settings):
    r = ww(settings)
    host = FakeHost(settings=settings)
    capture.stop(host, settings, r, {"bennu-capture": "c-7"})
    assert host.calls[0][3:] == [
        *("phenix", "experiment", "capture", "stop", "ebwes-ww-values", "c-7")
    ]
    dst = capture.out_dir(board_dir(settings, r.board.name), item(r))
    assert host.calls[-1] == [
        "docker",
        "cp",
        f"phenix:{settings.phenix_dir}/images/ebwes-ww-values/files/burger-bennu-capture.pcapng",
        str(dst / "burger-bennu-capture.pcapng"),
    ]
    assert not (dst / capture.ERROR).exists()


def test_stop_records_a_file_that_did_not_come_back(settings):
    r = ww(settings)
    host = FakeHost({"docker cp": subprocess.CompletedProcess([], 1, "", "")}, settings)
    capture.stop(host, settings, r, {"bennu-capture": "c-7"})
    dst = capture.out_dir(board_dir(settings, r.board.name), item(r))
    assert "could not be copied back" in (dst / capture.ERROR).read_text()


def _up(settings, monkeypatch, r, fail_at=None):
    rd = board_dir(settings, r.board.name)
    rd.mkdir(parents=True)
    (rd / "state.json").write_text(json.dumps({"linux_only": True}))
    (rd / "manifest.json").write_text("{}")
    runs = [{"name": "health"}, {"name": "main"}, {"name": "extras"}]
    monkeypatch.setattr(experiment, "compose", lambda res, man: ([], runs))
    events = []

    def run(res, settings, host, runs, i, *a):
        events.append(("run", runs[i]["name"]))
        if i == fail_at:
            raise RuntimeError("scorch broke")

    monkeypatch.setattr(experiment, "_scorch_run", run)
    monkeypatch.setattr(capture, "start", lambda *a: events.append("start") or {"x": "1"})
    monkeypatch.setattr(capture, "stop", lambda *a: events.append("stop"))
    return events


def test_scorch_captures_from_after_health_to_the_last_run(settings, monkeypatch):
    r = ww(settings)
    events = _up(settings, monkeypatch, r)
    experiment.scorch(r, settings, None, None, 0)
    assert events == [("run", "health"), "start", ("run", "main"), ("run", "extras"), "stop"]


def test_scorch_stops_the_capture_when_a_run_raises(settings, monkeypatch):
    r = ww(settings)
    events = _up(settings, monkeypatch, r, fail_at=1)
    with pytest.raises(RuntimeError):
        experiment.scorch(r, settings, None, None, 0)
    assert events == [("run", "health"), "start", ("run", "main"), "stop"]


def test_scorch_of_the_health_run_alone_captures_nothing(settings, monkeypatch):
    r = ww(settings)
    events = _up(settings, monkeypatch, r)
    experiment.scorch(r, settings, None, 0, 0)
    assert events == [("run", "health")]


def test_scorch_without_a_started_capture_stops_nothing(settings, monkeypatch):
    r = ww(settings)
    events = _up(settings, monkeypatch, r)
    monkeypatch.setattr(capture, "start", lambda *a: events.append("start") or {})
    experiment.scorch(r, settings, None, None, 0)
    assert "stop" not in events


def test_verify_reads_the_capture_or_fails_with_why(settings):
    r = ww(settings)
    rd = board_dir(settings, r.board.name)
    it = item(r)
    d = capture.out_dir(rd, it)
    (rows,) = [verify._item_rows(r, {}, rd, [], None)]
    mine = [x for x in rows if x.item == "bennu-capture"]
    assert mine[0].reason.startswith("no output found at (no loop dirs)")
    d.mkdir(parents=True)
    (d / "burger-bennu-capture.pcapng").write_bytes(b"\x0a\x0d\x0d\x0a")
    mine = [x for x in verify._item_rows(r, {}, rd, [], None) if x.item == "bennu-capture"]
    assert mine[0].check == "files" and mine[0].verdict == "ok"
    (d / capture.ERROR).write_text("did not start: too old\n")
    mine = [x for x in verify._item_rows(r, {}, rd, [], None) if x.item == "bennu-capture"]
    assert [(x.check, x.verdict, x.reason) for x in mine] == [
        ("experiment capture", "FAIL", "did not start: too old")
    ]


def test_fetch_copies_a_single_file_without_a_container(settings, tmp_path):
    import dataclasses

    from burger.shell import Host

    src = tmp_path / "a.pcapng"
    src.write_bytes(b"pcap")
    host = Host(dataclasses.replace(settings, ctr=""))
    assert host.fetch(src, tmp_path / "out" / "a.pcapng")
    assert (tmp_path / "out" / "a.pcapng").read_bytes() == b"pcap"
