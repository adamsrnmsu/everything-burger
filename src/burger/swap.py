"""Swap a compose container (minimega or phēnix) to burger's own build and back, and the
docker compose helpers that takes."""

import json
import time
import urllib.error
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import yaml
from loguru import logger

from burger.config import BurgerError, Settings


def running_experiments(host, hint: str = "") -> list[str]:
    """Names of the running experiments. `hint` ends the error when they cannot be listed:
    what else the caller's command offers (update's --force; install, up and down have none)."""
    try:
        data = host.api("/experiments")
    except (OSError, urllib.error.URLError) as e:
        raise BurgerError(f"cannot list phēnix experiments ({e}); fix BURGER_API{hint}") from None
    if data is None:  # Host.api turns HTTP 400/404/500 into None
        raise BurgerError(
            f"phēnix answered the experiments request with an error; check the phēnix API{hint}"
        )
    exps = data.get("experiments") if isinstance(data, dict) else data
    return [e["name"] for e in exps or [] if e.get("running")]


def wait_phenix(host, timeout: int, clock=time) -> None:
    """Poll `phenix version` and `phenix mm version` until both answer."""
    deadline = clock.time() + timeout
    while True:
        cmds = (("version",), ("mm", "version"))
        if all(host.phenix(*c, check=False, capture=True).returncode == 0 for c in cmds):
            return
        if clock.time() > deadline:
            raise BurgerError(f"phenix and minimega not answering {timeout}s after the update")
        clock.sleep(5)


OVERRIDE = "minimega/compose.override.yml"
OVERRIDES = (OVERRIDE, "phenix/compose.override.yml")  # one per service burger swaps


def burger_override(s: Settings, service: str = "minimega") -> Path:
    """The compose file burger adds to run its own minimega (or phenix) image. One file per
    service: each swap writes its own, so neither overwrites the other's."""
    return s.work / service / "compose.override.yml"


def container_labels(host, name: str) -> dict:
    cmd = ["docker", "inspect", "-f", "{{json .Config.Labels}}", name]
    res = host.run(cmd, check=False, capture=True)
    return (json.loads(res.stdout.strip() or "null") if res.returncode == 0 else None) or {}


def compose_labels(host, name: str) -> dict | None:
    """The compose project facts of a container, None when compose does not manage it.
    The files are the project's own: burger's minimega override is left out, so a
    command built from them puts the stock service back."""
    labels = container_labels(host, name)
    wd = labels.get("com.docker.compose.project.working_dir")
    files = labels.get("com.docker.compose.project.config_files")
    svc = labels.get("com.docker.compose.service")
    if not (wd and files and svc):
        return None
    project = labels.get("com.docker.compose.project")
    # by name, not by this checkout's path: another checkout or BURGER_WORK may have swapped
    own = [f for f in files.split(",") if not f.endswith(tuple(f"/{o}" for o in OVERRIDES))]
    return {"dir": wd, "files": own, "service": svc, "project": project}


def recreate(host, ctr: str, override: Path, service: dict | None, timeout: int = 180) -> None:
    """Recreate the compose service of container `ctr`, with `service` (image, labels) from
    the `override` file, or stock for None. Burger's swaps of minimega and phēnix share this."""
    c = compose_labels(host, ctr)
    if c is None:
        raise BurgerError(
            f"container '{ctr}' is not managed by docker compose; it must run under "
            "docker compose for burger to swap its image"
        )
    extra = []
    if service:
        override.parent.mkdir(parents=True, exist_ok=True)
        override.write_text(yaml.safe_dump({"services": {c["service"]: service}}))
        extra = ["-f", override]
    # c's files never include burger's overrides, so without `extra` this is the stock service
    host.run([*compose(c), *extra, "up", "-d", "--no-deps", "--force-recreate", c["service"]])
    wait_phenix(host, timeout)


def compose(c: dict) -> list[str]:
    """`docker compose` aimed at the project the container belongs to, whatever it was
    started with (-p, COMPOSE_PROJECT_NAME): else docker derives a name and duplicates it."""
    cmd = ["docker", "compose", *(["-p", c["project"]] if c["project"] else [])]
    cmd += ["--project-directory", c["dir"]]
    return cmd + [a for f in c["files"] for a in ("-f", f)]


def short(image: str | None) -> str:
    """An image's tag, as the messages show it."""
    return image.split(":", 1)[1] if image else "stock"


@dataclass(frozen=True)
class Swap:
    """One container burger swaps: its names, and what differs from the other one."""

    name: str  # "minimega" / "phenix": the override file, burger's labels, log and error text
    label: str  # "minimega" / "phēnix": the error naming the container
    env: str  # the setting that names the container
    effect: str  # what changing it does to a running experiment
    ctr: Callable[[Settings], str]
    default_image: Callable[[str], str]  # the tag of a commit's plain build
    # (host, s): run after each recreate, and when burger's build already runs
    after: Callable = lambda host, s: None

    @property
    def sha_label(self) -> str:
        """The label on a container burger swapped in: the commit it runs."""
        return f"burger.{self.name}"

    @property
    def image_label(self) -> str:
        """The label with the image tag, which also tells two builds of one commit apart."""
        return f"burger.{self.name}.image"

    def _labels(self, host, s: Settings) -> dict:
        return container_labels(host, self.ctr(s)) if self.ctr(s) else {}

    def running_sha(self, host, s: Settings) -> str | None:
        """The commit of burger's build in the running container, None on stock."""
        return self._labels(host, s).get(self.sha_label)

    def running_image(self, host, s: Settings) -> str | None:
        """The tag of burger's build in the running container, None on stock.
        A swap from before the image label ran the plain build of its commit."""
        got = self._labels(host, s)
        sha = got.get(self.sha_label)
        return got.get(self.image_label) or (self.default_image(sha) if sha else None)

    def _recreate(self, host, s: Settings, sha: str | None, image: str | None) -> None:
        """Recreate the compose service on burger's `image` of `sha`, or stock for None. For
        minimega this kills every VM, so the callers check that no experiment runs."""
        service = None
        if sha:
            service = {
                "image": image,
                "pull_policy": "never",
                "labels": {self.sha_label: sha, self.image_label: image},
            }
        recreate(host, self.ctr(s), burger_override(s, self.name), service)
        if not sha and self.running_sha(host, s):  # the override came back: its path did not match
            raise BurgerError(
                f"{self.name} container '{self.ctr(s)}' still runs burger's build after the "
                "restore; recreate it from the project's own compose files by hand"
            )
        self.after(host, s)

    def ensure(self, host, s: Settings, want: str | None, image: str | None = None) -> None:
        """Make the running container the one the board wants: burger's build `image` of commit
        `want` (default its plain build), or stock for None, which also undoes a swap a killed
        run left behind. The image must match, not only the commit: a plain and a layered build
        of one commit are different (burger-fr8)."""
        ctr = self.ctr(s)
        if not ctr:
            if want:
                raise BurgerError(
                    f"this switchboard runs on its own {self.label}, which burger swaps into the "
                    f"{self.label} container: set {self.env} to its name"
                )
            return
        image = (image or self.default_image(want)) if want else None
        have = self.running_image(host, s)
        if have == image:
            if want:
                self.after(host, s)
            return
        if running := running_experiments(host):
            raise BurgerError(
                f"experiments running: {', '.join(running)}; changing {self.name} "
                f"({short(have)} -> {short(image)}) {self.effect}, "
                "so bring them down first (burger down <board>)"
            )
        self._recreate(host, s, want, image)
        logger.info("{} container '{}' now runs {}", self.name, ctr, image or "stock")

    def restore(self, host, s: Settings) -> None:
        """Put stock back after a board that swapped it, unless VMs still need it."""
        if self.running_sha(host, s) is None:
            return
        if running := running_experiments(host):
            logger.warning(
                "{} stays on {} while experiments run ({}); burger down the last of them "
                "restores stock",
                self.name,
                self.running_image(host, s),
                ", ".join(running),
            )
            return
        self._recreate(host, s, None, None)
        logger.info("{} container '{}' is back on stock", self.name, self.ctr(s))
