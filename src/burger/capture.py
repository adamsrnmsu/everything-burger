"""Items of kind capture: one phēnix experiment capture each (minimega 3.4.0 or later), from
the end of the health run to the end of the board's last run, copied back for the checks."""

import re
import shutil
from pathlib import Path

from loguru import logger

from burger.vcs import board_dir

_STARTED = re.compile(r"Started experiment capture (\S+) of ")
ERROR = "capture-error.txt"  # why a capture did not start or come back, for verify


def out_dir(rd: Path, item) -> Path:
    """Where a capture item's file lands, under the board's directory rd."""
    return rd / "results" / "capture" / item.name


def _start_args(exp: str, item) -> list[str]:
    cfg = item.config
    args = ["experiment", "capture", "start", exp, "--name", f"burger-{item.name}"]
    args += [a for v in cfg.get("vlans") or [] for a in ("--vlan", v)]
    return args + (["--filter", cfg["filter"]] if cfg.get("filter") else [])


def _failed(dst: Path, why: str) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    (dst / ERROR).write_text(why + "\n")


def _src(settings, exp: str, item) -> str:
    """The capture's file where phēnix runs: the --name burger gives it, plus the .pcapng
    phēnix adds (phēnix main b1b8bee8 prints an empty path after "into", so not read from there)."""
    return f"{settings.phenix_dir}/images/{exp}/files/burger-{item.name}.pcapng"


def start(host, settings, res) -> dict[str, str]:
    """Start a capture per capture item: {item name: capture id}. A refusal is kept
    in the item's results for verify and does not stop the run."""
    started = {}
    for item in (i for i in res.items if i.kind == "capture"):
        dst = out_dir(board_dir(settings, res.board.name), item)
        shutil.rmtree(dst, ignore_errors=True)
        # an earlier run's file: phēnix refuses a name a file in the files directory has
        host.ctr("rm", "-f", _src(settings, res.board.exp, item), check=False)
        got = host.phenix(*_start_args(res.board.exp, item), check=False, capture=True)
        m = _STARTED.search(got.stdout or "")
        if got.returncode or not m:
            why = " ".join(f"{got.stdout or ''} {got.stderr or ''}".split())[-300:]
            logger.warning("experiment capture {} did not start: {}", item.name, why)
            _failed(dst, f"did not start: {why}")
            continue
        logger.info("experiment capture {} started: {}", item.name, m[1])
        started[item.name] = m[1]
    return started


def stop(host, settings, res, started: dict[str, str]) -> None:
    """Stop each started capture and copy its file into the item's results."""
    exp = res.board.exp
    for item in (i for i in res.items if i.name in started):
        host.phenix(
            "experiment", "capture", "stop", exp, started[item.name], check=False, capture=True
        )
        dst = out_dir(board_dir(settings, res.board.name), item)
        src = _src(settings, exp, item)
        if not host.fetch(src, dst / Path(src).name):
            _failed(dst, f"stopped, but {src} could not be copied back")
