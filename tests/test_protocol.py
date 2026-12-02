import shutil
import struct
import subprocess

import pytest

from burger.checks import protocol
from tests.conftest import make_ctx
from tests.fakes import FakeHost
from tests.test_pcap import classic, eth

A = protocol._AGG
# `tshark -T fields -e frame.number -e dnp3.al.ana.int -e dnp3.al.ana.float -e dnp3.al.ana.double`
# of a rig DNP3 capture (rtu-2, class 0 poll): the analogs arrive as doubles, 9 points.
DNP3 = "\n".join(
    f"{n}\t0{A}0\t\t{x}{A}15{A}{x}{A}0{A}0{A}0{A}0{A}1{A}-1"
    for n, x in ((3, "10.825"), (8, "10.325"), (13, "9.825"))
)
COLS = ["frame.number", "dnp3.al.ana.int", "dnp3.al.ana.float", "dnp3.al.ana.double"]
ANA = ["dnp3.al.ana.float", "dnp3.al.ana.double"]  # int carries the binary points here
DNP3_ANA = "\n".join("\t".join(line.split("\t")[2:]) for line in DNP3.splitlines())  # -e ANA


@pytest.mark.parametrize(
    "fields,want",
    [
        ([], 3),
        ([{"field": ANA, "at": 1, "equals": "15"}], 3),
        ([{"field": ANA, "at": 0, "equals": "10.325"}], 1),
        ([{"field": ANA, "equals": "10.325"}], 1),
        ([{"field": ANA, "at": 2, "equals": "10.325"}], 1),
        ([{"field": ANA, "at": 3, "equals": "10.325"}], 0),  # 10.325 is point 0 and 2 only
        ([{"field": ANA, "at": 9}], 0),  # no 10th point
        ([{"field": "dnp3.al.ana.float"}], 0),  # never present
        ([{"field": "dnp3.al.ana.double", "matches": r"^9\.8"}], 1),
        ([{"field": "dnp3.al.ana.int", "equals": 0}, {"field": ANA, "equals": "-1"}], 3),
        ([{"field": "frame.number", "equals": "8"}, {"field": ANA, "equals": "10.825"}], 0),
    ],
)
def test_count_reads_fields_candidates_and_occurrences(fields, want):
    assert protocol.count(DNP3, COLS, fields) == want


def test_columns_keep_each_field_once_in_order():
    spec = {"fields": [{"field": ANA}, {"field": "x"}, {"field": "dnp3.al.ana.double"}]}
    assert protocol._columns(spec) == [*ANA, "x"]


SPEC = {"glob": "*.pcap", "filter": "dnp3", "fields": [{"field": ANA, "equals": "10.325"}]}


def _ctx(settings, tmp_path, host, files=("a.pcap",)):
    ctx, loop = make_ctx(settings, tmp_path)
    for f in files:
        (loop / f).write_bytes(b"pcap")
    ctx.host = host
    return ctx


def test_protocol_pipes_each_capture_into_tshark_where_phenix_runs(settings, tmp_path):
    out = subprocess.CompletedProcess([], 0, DNP3_ANA, "")
    host = FakeHost({"docker exec -i phenix tshark": out}, settings=settings)
    r = protocol.protocol(SPEC, _ctx(settings, tmp_path, host, ("a.pcap", "b.pcap")))
    assert (r.verdict, r.check) == ("ok", "protocol")
    assert r.reason == "2 packet(s) matching 'dnp3' with the field values, need 1"
    assert len(r.paths) == 2
    assert host.calls[0] == [
        *("docker", "exec", "-i", settings.ctr, "tshark", "-n", "-r", "-", "-Y", "dnp3"),
        *("-T", "fields", "-E", "occurrence=a", "-E", f"aggregator={A}"),
        *("-e", ANA[0], "-e", ANA[1]),
    ]


def test_protocol_native_phenix_and_min_packets(settings, tmp_path):
    import dataclasses

    native = dataclasses.replace(settings, ctr="")
    host = FakeHost({"tshark": subprocess.CompletedProcess([], 0, DNP3_ANA, "")}, settings=native)
    r = protocol.protocol({**SPEC, "min_packets": 2}, _ctx(settings, tmp_path, host))
    assert (r.verdict, r.reason) == (
        "FAIL",
        "1 packet(s) matching 'dnp3' with the field values, need 2",
    )
    assert host.calls[0][:2] == ["tshark", "-n"]
    host.responses = {"tshark": subprocess.CompletedProcess([], 0, "3\n8\n13\n", "")}
    r = protocol.protocol({**SPEC, "fields": [], "min_packets": 3}, _ctx(settings, tmp_path, host))
    assert host.calls[-1][-2:] == ["-e", "frame.number"]  # no fields: still one per packet
    assert r.verdict == "ok"


@pytest.mark.parametrize(
    "rc,stderr,verdict,reason",
    [
        (127, 'exec: "tshark": executable file not found in $PATH', "WARN", "not installed"),
        (127, "tshark not found", "WARN", "not installed"),
        (1, "dissector not found", "FAIL", "a.pcap: tshark: dissector not found"),
        (2, 'tshark: "dnp4" is neither a field nor a protocol name.', "FAIL", "a.pcap: tshark:"),
    ],
)
def test_protocol_tshark_missing_warns_other_errors_fail(
    settings, tmp_path, rc, stderr, verdict, reason
):
    host = FakeHost({"docker": subprocess.CompletedProcess([], rc, "", stderr)}, settings=settings)
    r = protocol.protocol(SPEC, _ctx(settings, tmp_path, host))
    assert r.verdict == verdict and reason in r.reason


def test_protocol_without_captures_or_host(settings, tmp_path):
    r = protocol.protocol(SPEC, _ctx(settings, tmp_path, FakeHost(settings=settings), ()))
    assert r.verdict == "FAIL" and r.reason.startswith("no output found")
    r = protocol.protocol(SPEC, _ctx(settings, tmp_path, None))
    assert (r.verdict, r.reason) == ("WARN", "no host to run tshark on")


def modbus_response(*regs, seq=1):
    """One Ethernet frame: a Modbus/TCP read-holding-registers response from port 502."""
    pdu = struct.pack(">BB", 3, 2 * len(regs)) + struct.pack(f">{len(regs)}H", *regs)
    mbap = struct.pack(">HHHB", 1, 0, len(pdu) + 1, 1)
    tcp = struct.pack(">HHIIBBHHH", 502, 40000, seq, 1, 0x50, 0x18, 65535, 0, 0)
    payload = tcp + mbap + pdu
    ip = struct.pack(">BBHHHBBH4s4s", 0x45, 0, 20 + len(payload), 0, 0, 64, 6, 0,
                     b"\1\1\1\1", b"\2\2\2\2") + payload  # fmt: skip
    return eth(ip)


@pytest.mark.skipif(not shutil.which("tshark"), reason="tshark not installed")
def test_protocol_against_real_tshark(settings, tmp_path):
    import dataclasses

    from burger.shell import Host

    ctx, loop = make_ctx(settings, tmp_path)
    (loop / "a.pcap").write_bytes(
        classic([modbus_response(7, 4242, 9), modbus_response(1, 2, seq=100)])
    )
    ctx.host = Host(dataclasses.replace(settings, ctr=""))
    spec = {"glob": "*.pcap", "filter": "modbus.func_code == 3"}
    want = {"field": ["modbus.regval_uint16"], "at": 1, "equals": 4242}
    assert protocol.protocol({**spec, "fields": [want]}, ctx).verdict == "ok"
    assert protocol.protocol({**spec, "fields": [{**want, "at": 0}]}, ctx).verdict == "FAIL"
    assert protocol.protocol({**spec, "min_packets": 2}, ctx).verdict == "ok"
