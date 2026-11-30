from dataclasses import dataclass, field
from pathlib import Path

from burger.config import BurgerError, Settings
from burger.loader import load_yaml

ROUTES_DIR = Path(__file__).resolve().parents[2] / "routes"
_LISTS = ("bennu_nodes", "drop_nodes", "windows_images", "images")
_FIELDS = {
    "topology_dir",
    "files",
    "base",
    "injects",
    "rtus",
    "provider",
    "ics_port",
    "ics_iface",
    "image_map",
    "arm64_base",
    "linux_poller",
    "minimega_layer",
    "phenix_sed",
    *_LISTS,
}


@dataclass
class Route:
    name: str
    topology_dir: str | None
    files: tuple[str, str] | None
    base: dict | None
    values: dict  # rtus, provider, ics_port: what items refer to as {route.<key>}
    bennu_nodes: list[str] = field(default_factory=list)
    drop_nodes: list[str] = field(default_factory=list)
    windows_images: list[str] = field(default_factory=list)
    images: list[str] = field(default_factory=list)  # empty: bennu.qc2, minirouter.qc2
    # image_map renames the images of nodes burger injects (kali.qc2 -> kali-arm64.qc2); a
    # route with one is an arm64 range, so those nodes also get the arm64 hardware block.
    image_map: dict[str, str] = field(default_factory=dict)
    # The range's own nodes need the arm64 hardware block too (its topology was written for
    # amd64, such as CherryMountain Brewery's), not only the nodes burger injects.
    arm64_base: bool = False
    unset: list[str] = field(default_factory=list)
    # The Modbus poller (OPC) is a Linux VM, so checks marked `windows: true` on its traffic
    # still run under --linux-only.
    linux_poller: bool = False
    # A Dockerfile the range builds on top of upstream minimega; minimega boards get it too.
    minimega_layer: str | None = None
    # A sed script applied to sceptre-phenix's docker/Dockerfile before a phenix: board builds it.
    phenix_sed: str | None = None
    # The phenix-injects directory of a phēnix workflow directory (a `base` route). `up` copies
    # it to <phenix dir>/injects/<experiment>, where `phenix workflow apply -b <experiment>`
    # would put it, so the topology's /phenix/injects/${BRANCH_NAME}/ paths resolve.
    injects: str | None = None

    def skips_windows(self, linux_only: bool) -> bool:
        return linux_only and not self.linux_poller

    @property
    def arm64(self) -> bool:
        return bool(self.image_map)


def _check_needs(path: Path, doc: dict) -> None:
    if doc.get("injects") and not doc.get("base"):
        raise BurgerError(f"{path}: injects needs base (a phēnix workflow directory's files)")
    if doc.get("arm64_base") and not doc.get("image_map"):
        raise BurgerError(f"{path}: arm64_base needs image_map (the range's -arm64 images)")


def load_route(name: str, settings: Settings) -> Route:
    path = ROUTES_DIR / f"{name}.yaml"
    if not path.is_file():
        known = ", ".join(sorted(p.stem for p in ROUTES_DIR.glob("*.yaml")))
        raise BurgerError(f"no route '{name}' (known: {known})")
    doc, unset = load_yaml(path, _FIELDS)
    _check_needs(path, doc)
    files = doc.get("files")
    return Route(
        name=name,
        topology_dir=doc.get("topology_dir"),
        files=tuple(files) if files else None,
        base=doc.get("base"),
        values={k: doc[k] for k in ("rtus", "provider", "ics_port", "ics_iface") if k in doc},
        image_map=doc.get("image_map") or {},
        arm64_base=bool(doc.get("arm64_base")),
        linux_poller=bool(doc.get("linux_poller")),
        minimega_layer=doc.get("minimega_layer"),
        phenix_sed=doc.get("phenix_sed"),
        injects=doc.get("injects"),
        unset=unset,
        **{k: doc.get(k) or [] for k in _LISTS},
    )
