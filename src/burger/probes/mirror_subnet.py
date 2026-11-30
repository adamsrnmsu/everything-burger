"""mirror-subnet: the mirror app really set up this experiment's mirror (apps #224/#227).

The mirror app used to log a failed post-start and exit 0, and experiments created before any
of them started all got the default mirror subnet, so OVS rejected the second GRE port with the
same remote_ip. This reads the experiment's mirror status, the GRE port in OVS for each mirror
target, the target's address in the topology, and every other stored experiment's mirror subnet.
"""

import ipaddress
import json

from burger.checks import Row
from burger.config import BurgerError

ITEM = "mirror-subnet"


def _exp(host, name: str) -> dict:
    got = host.phenix("cfg", "get", f"experiment/{name}", "-o", "json", check=False, capture=True)
    if got.returncode:
        raise BurgerError(f"phenix cfg get experiment/{name}: {(got.stderr or '').strip()[-200:]}")
    return json.loads(got.stdout)


def _mirror_targets(spec: dict) -> list:
    apps = (spec.get("scenario") or {}).get("apps") or []
    app = next((a for a in apps if a.get("name") == "mirror"), {})
    return app.get("hosts") or []


def _nodes(spec: dict) -> dict:
    nodes = (spec.get("topology") or {}).get("nodes") or []
    return {(n.get("general") or {}).get("hostname"): n for n in nodes}


def _iface_addr(node: dict, want: str | None) -> str:
    """The last interface named `want` that has an address, as address/mask; else ''."""
    addr = ""
    for i in (node.get("network") or {}).get("interfaces") or []:
        if i.get("name") == want and i.get("address"):
            addr = f"{i['address']}/{i.get('mask', 24)}"
    return addr


def _hosts(exp: dict) -> dict[str, str]:
    """Mirror target hostname -> its mirror interface's address/mask, from the topology."""
    spec = exp.get("spec") or {}
    nodes = _nodes(spec)
    out = {}
    for h in _mirror_targets(spec):
        want = (h.get("metadata") or {}).get("interface")
        addr = _iface_addr(nodes.get(h.get("hostname")) or {}, want)
        if addr:
            out[h["hostname"]] = addr
    return out


def _mirror_status(exp: dict) -> dict:
    return ((exp.get("status") or {}).get("apps") or {}).get("mirror") or {}


def _subnets(exp: dict) -> set:
    nets = {ipaddress.ip_interface(a).network for a in _hosts(exp).values()}
    st = _mirror_status(exp)
    if st.get("subnet"):
        nets.add(ipaddress.ip_network(st["subnet"], strict=False))
    return nets


def _ovs(host, s, *args) -> str:
    # ponytail: single-host rig, OVS in the minimega container; a cluster needs `mesh send`.
    got = host.run(["docker", "exec", s.mm_ctr, "ovs-vsctl", *args], check=False, capture=True)
    return got.stdout.strip() if not got.returncode else f"<{(got.stderr or '').strip()}>"


def _row(check: str, ok: bool, why: str) -> Row:
    return Row(ITEM, check, "ok" if ok else "FAIL", "" if ok else why, [])


def _status_row(st: dict) -> Row:
    mirrors = st.get("mirrors") or {}
    ok = bool(st.get("subnet") and mirrors)
    why = (
        f"no mirror app status (subnet {st.get('subnet')!r}, {len(mirrors)} mirrors): "
        "post-start failed without failing the stage"
    )
    return _row("post-start status", ok, why)


def _gre_row(host, s, vm: str, cfg: dict) -> Row:
    port, ip = cfg.get("mirrorName", ""), cfg.get("ip", "")
    kind = _ovs(host, s, "get", "interface", port, "type")
    remote = _ovs(host, s, "get", "interface", port, "options:remote_ip").strip('"')
    err = _ovs(host, s, "get", "interface", port, "error").strip('"')
    ok = kind == "gre" and remote == ip and err in ("[]", "")
    why = f"port {port}: type {kind}, remote_ip {remote}, want {ip}, error {err}"
    return _row(f"gre port {vm}", ok, why)


def _addr_row(vm: str, ip: str, addr: str, net) -> Row:
    ok = bool(addr) and addr.split("/")[0] == ip and ipaddress.ip_address(ip) in net
    why = f"topology {addr or 'none'}, status ip {ip}, subnet {net}"
    return _row(f"target address {vm}", ok, why)


def _other_names(host, name: str) -> list[str]:
    data = host.api("/experiments") or {}
    others = (data.get("experiments") if isinstance(data, dict) else data) or []
    return [n for n in (o.get("name") for o in others) if n and n != name]


def _clashes(host, name: str, net) -> list[str]:
    return [
        n for n in _other_names(host, name) if any(o.overlaps(net) for o in _subnets(_exp(host, n)))
    ]


def run(host, s, res, man) -> list[Row]:
    name = res.board.exp
    exp = _exp(host, name)
    st = _mirror_status(exp)
    rows = [_status_row(st)]
    if not st.get("subnet"):
        return rows
    net = ipaddress.ip_network(st["subnet"], strict=False)

    targets = _hosts(exp)
    for vm, cfg in sorted((st.get("mirrors") or {}).items()):
        rows.append(_gre_row(host, s, vm, cfg))
        rows.append(_addr_row(vm, cfg.get("ip", ""), targets.get(vm, ""), net))

    clash = _clashes(host, name, net)
    rows.append(_row("subnet unique", not clash, f"{net} also used by {', '.join(clash)}"))
    return rows
