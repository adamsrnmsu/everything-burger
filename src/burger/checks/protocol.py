"""tshark-dissected packets: the pcap check counts packets on a port, this one asserts on
protocol field values (a Modbus register, a DNP3 analog value).

    - protocol:
        glob: "*.pcap"
        filter: dnp3.al.ana            # any tshark/Wireshark display filter
        fields:                        # each must hold on a matching packet
          - field: [dnp3.al.ana.int, dnp3.al.ana.flt]   # candidates: first one present
            at: 3                      # the 4th occurrence in the packet (point index)
            equals: "4242"             # or matches: <regex>; neither = present
        min_packets: 1

tshark runs where phēnix runs (its container has it), reading each capture on stdin.
"""

import re

from burger.checks.base import CheckContext, Row, find, missing, row

_AGG = "\x1f"  # between a field's occurrences: no protocol value carries it


def _names(cond: dict) -> list[str]:
    f = cond["field"]
    return [f] if isinstance(f, str) else list(f)


def _columns(spec: dict) -> list[str]:
    """The fields tshark prints, each once; with none asked, frame.number (one per packet)."""
    names = dict.fromkeys(n for c in spec.get("fields", []) for n in _names(c))
    return list(names) or ["frame.number"]


def _holds(cond: dict, values: dict[str, list[str]]) -> bool:
    got = next((values[n] for n in _names(cond) if values.get(n)), [])
    if "at" in cond:
        got = got[cond["at"] : cond["at"] + 1]
    if "equals" in cond:
        return str(cond["equals"]) in got
    if "matches" in cond:
        return any(re.search(cond["matches"], v) for v in got)
    return bool(got)


def count(lines: str, columns: list[str], fields: list[dict]) -> int:
    """Packets (lines of `tshark -T fields`) on which every field condition holds."""
    n = 0
    for line in lines.splitlines():
        cells = line.split("\t")
        values = {
            c: [v for v in cell.split(_AGG) if v] for c, cell in zip(columns, cells, strict=True)
        }
        n += all(_holds(c, values) for c in fields)
    return n


def _tshark(host, path, spec: dict, columns: list[str]):
    cmd = ["tshark", "-n", "-r", "-", "-Y", spec["filter"], "-T", "fields"]
    cmd += ["-E", "occurrence=a", "-E", f"aggregator={_AGG}"]
    cmd += [a for c in columns for a in ("-e", c)]
    ctr = host.s.ctr
    with open(path, "rb") as f:
        return host.run([*(["docker", "exec", "-i", ctr] if ctr else []), *cmd],
                        check=False, capture=True, stdin=f)  # fmt: skip


def protocol(spec: dict, ctx: CheckContext) -> Row:
    found = find(spec, ctx)
    if not found:
        return missing(spec, ctx, "protocol")
    if ctx.host is None:
        return Row(ctx.item.name, "protocol", "WARN", "no host to run tshark on", [])
    columns, fields = _columns(spec), spec.get("fields", [])
    total = 0
    for p in found:
        res = _tshark(ctx.host, p, spec, columns)
        if res.returncode == 127:  # docker exec, or Host.run, found no tshark to run
            why = "tshark is not installed where phēnix runs"
            return Row(ctx.item.name, "protocol", "WARN", why, [str(x) for x in found])
        if res.returncode:
            return row(ctx, "protocol", False, f"{p.name}: tshark: {res.stderr[-200:]}", found)
        total += count(res.stdout, columns, fields)
    need = spec.get("min_packets", 1)
    why = f"{total} packet(s) matching {spec['filter']!r} with the field values, need {need}"
    return row(ctx, "protocol", total >= need, why, found)
