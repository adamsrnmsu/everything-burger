import json
import os
import shlex
import shutil
import subprocess
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path

from loguru import logger

from burger import ui
from burger.config import GIT_SAFE, BurgerError, Settings
from burger.site import redact

TAIL = 20  # lines of a streamed command's output kept for its error message


def _failed(cmd: list[str], res, shown: bool) -> BurgerError:
    """A failed command's error, with its output when it was captured or streamed."""
    detail = f"\n{res.stdout}{res.stderr}" if shown else ""
    return BurgerError(redact(f"command failed ({res.returncode}): {shlex.join(cmd)}{detail}"))


def _shown(line: str) -> None:
    """A streamed line: into the output pane, and into burger.log (debug)."""
    logger.debug("| {}", line.rstrip("\n"))
    ui.output(line)


INSTALLED = "/tmp/burger/installed.json"  # which board and apps commit phēnix has
# Starts a minimega command whose answer burger parses; the column names come next.
MM_CSV = ".csv true .headers false .annotate false .columns"


class Host:
    """Everything that touches the machine: commands, the phēnix container, the REST API."""

    def __init__(self, settings: Settings, site=None):
        self.s = settings
        self.site = site  # burger.site.Site, or None without a site file

    def _wrap(self, cmd, kw):
        """The command with git's safe options and, on a site, its git args and env."""
        if cmd and cmd[0] == "git":
            cmd = ["git", *GIT_SAFE, *cmd[1:]]
        if self.site and cmd and cmd[0] in ("git", "gh"):
            bundle = self.site.bundle(self.s.work)
            if cmd[0] == "git":
                cmd = ["git", *self.site.git_args(bundle), *cmd[1:]]
            kw = {**kw, "env": {**os.environ, **kw.get("env", {}), **self.site.host_env(bundle)}}
        return cmd, kw

    def run(self, cmd, check=True, capture=False, **kw):
        cmd, kw = self._wrap([str(c) for c in cmd], kw)
        logger.debug("+ {}", redact(shlex.join(cmd)))
        streamed = not capture and kw.keys() <= {"cwd", "env"} and ui.is_live()
        try:
            if streamed:  # into the live view's output pane, not the terminal under it
                res = self.stream(cmd, _shown, **kw)
            else:
                res = subprocess.run(cmd, check=False, text=True, capture_output=capture, **kw)
        except FileNotFoundError:
            if check:
                raise BurgerError(f"{cmd[0]} not found on PATH") from None
            return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found")
        if check and res.returncode != 0:
            raise _failed(cmd, res, shown=capture or streamed)
        return res

    @staticmethod
    def stream(cmd, on_line, **kw) -> subprocess.CompletedProcess:
        """Run cmd with stdout and stderr merged, handing on_line each line as it arrives;
        the result's stdout is the last TAIL lines."""
        tail: deque[str] = deque(maxlen=TAIL)
        with subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace", **kw
        ) as proc:
            for line in proc.stdout:
                tail.append(line)
                on_line(line)
        return subprocess.CompletedProcess(cmd, proc.returncode, "".join(tail), "")

    def git(self, repo, *a, **kw):
        return self.run(["git", "-C", repo, *a], **kw)

    def ctr(self, *a, **kw):
        """Run a command where phēnix runs: inside its container, or on the host."""
        return self.run((["docker", "exec", self.s.ctr] if self.s.ctr else []) + list(a), **kw)

    def phenix(self, *a, **kw):
        return self.ctr("phenix", *a, **kw)

    def in_mm(self, *a, **kw):
        """Run a command inside the minimega container."""
        return self.run(["docker", "exec", self.s.mm_ctr, *a], **kw)

    def installed_apps(self) -> str | None:
        """The apps commit `burger install` last put where phēnix runs, None without one."""
        got = self.ctr("cat", INSTALLED, check=False, capture=True)
        try:
            return json.loads(got.stdout)["apps"] if got.returncode == 0 else None
        except (ValueError, KeyError, TypeError):
            return None

    def mmg(self, *a):
        """One minimega command outside any namespace, via the container.
        `minimega -e` exits 0 when the command fails, printing `Error (<host>): ...` on
        stderr, so such a line makes the returncode 1."""
        res = self.in_mm("minimega", "-e", " ".join(a), check=False, capture=True)
        lines = f"{res.stdout or ''}\n{res.stderr or ''}".splitlines()
        if not res.returncode and any(x.startswith("Error") for x in lines):
            res.returncode = 1
        return res

    def mm(self, exp, *a):
        """One minimega command in the experiment's namespace."""
        return self.mmg("namespace", exp, *a)

    def put(self, src, dst):
        """Copy a host file or directory's contents to dst where phēnix runs."""
        src = Path(src)
        parent = dst if src.is_dir() else str(Path(dst).parent)
        self.ctr("mkdir", "-p", parent)
        if self.s.ctr:
            self.run(["docker", "cp", f"{src}/." if src.is_dir() else src, f"{self.s.ctr}:{dst}"])
        elif src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)

    def fetch(self, src, dst) -> bool:
        shutil.rmtree(dst, ignore_errors=True)
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        if self.s.ctr:
            res = self.run(["docker", "cp", f"{self.s.ctr}:{src}", dst], check=False)
            return res.returncode == 0
        if not Path(src).exists():
            return False
        (shutil.copytree if Path(src).is_dir() else shutil.copy2)(src, dst)
        return True

    def api(self, path):
        req = urllib.request.Request(self.s.api + path)
        if self.s.token:
            req.add_header("X-Phenix-Auth-Token", f"Bearer {self.s.token}")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 500):  # how phēnix answers a missing name varies
                return None
            raise
