import hashlib
import os
import platform as machine
import shlex
import shutil
import tempfile
from pathlib import Path

from loguru import logger

from burger.config import BurgerError
from burger.site import build_dockerfile


def bennu_startup(man: dict) -> str:
    """Installs the round's bennu build before sceptre-start.sh runs
    (phenix-start.sh runs /etc/phenix/startup/* in glob order)."""
    lines = [
        "#!/bin/bash",
        "# everything-burger: install the round's bennu PR build",
        "echo '# burger bennu install log' >/var/log/burger-bennu.log",
    ]
    if man["bennu"].get("deb_version"):
        # The arm64 range images carry a source build under /usr/local, which PATH and ld.so find
        # before the deb's /usr: remove it so the PR build is the one that runs.
        lines.append(
            "rm -f /usr/local/bin/bennu-* /usr/local/lib/libbennu-* "
            "&& ldconfig >>/var/log/burger-bennu.log 2>&1"
        )
        lines.append("dpkg -i /root/burger-bennu.deb >>/var/log/burger-bennu.log 2>&1 && ldconfig")
        # The same image copies of libraries the deb ships (libopendnp3.so, with the DNP3 server
        # code) would still win in /usr/local/lib: remove them so the PR's libraries are loaded.
        lines.append(
            "for f in $(dpkg -L bennu | grep '^/usr/lib/lib.*[.]so$'); do "
            "rm -f /usr/local/lib/$(basename $f)*; done; ldconfig"
        )
    if man["bennu"].get("wheel"):
        w = " ".join(f"/root/{n}" for n in [*man["bennu"].get("wheels", []), man["bennu"]["wheel"]])
        # The wheel ships the repo's x86-64 swig _Endpoint.so, and replacing pybennu removes the
        # image's own build of it: on an aarch64 image keep that one, or no pybennu tool imports.
        swig = (
            "$(python3 -c 'import importlib.util as u; "
            'print(u.find_spec("pybennu").submodule_search_locations[0])\')/distributed/swig'
        )
        lines.append(
            f'SWIG={swig}; [ "$(uname -m)" = aarch64 ] && [ -f "$SWIG/_Endpoint.so" ] '
            '&& cp -a "$SWIG/_Endpoint.so" /root/_Endpoint.so.burger || true'
        )
        # --break-system-packages is unknown to pip < 23: retry without it.
        lines.append(
            f"pip3 install --no-deps --force-reinstall --break-system-packages {w} "
            f">>/var/log/burger-bennu.log 2>&1 || pip3 install --no-deps --force-reinstall {w} "
            ">>/var/log/burger-bennu.log 2>&1"
        )
        lines.append(
            "[ -f /root/_Endpoint.so.burger ] "
            '&& cp -a /root/_Endpoint.so.burger "$SWIG/_Endpoint.so" || true'
        )
    return "\n".join(lines) + "\n"


def injection(src: str, dst: str, description: str, executable: bool = False) -> dict:
    """One phēnix file injection; `executable` gives it mode 0755."""
    inj = {"src": src, "dst": dst, "description": f"burger: {description}"}
    if executable:
        inj["permissions"] = "0755"
    return inj


def bennu_injections(man: dict, stage_dir: str) -> list:
    bennu, script = man["bennu"], "00-burger-bennu.sh"
    inj = [
        injection(
            f"{stage_dir}/{script}",
            f"/etc/phenix/startup/{script}",
            "install bennu PR build",
            executable=True,
        )
    ]
    if bennu.get("deb_version"):
        inj.append(injection(f"{stage_dir}/bennu.deb", "/root/burger-bennu.deb", "bennu PR build"))
    if whl := bennu.get("wheel"):
        inj.append(injection(f"{stage_dir}/{whl}", f"/root/{whl}", "pybennu PR build"))
        inj += [
            injection(f"{stage_dir}/wheels/{n}", f"/root/{n}", "pybennu dependency")
            for n in bennu.get("wheels", [])
        ]
    return inj


def _docker_run(host, plat: list[str], mounts: list[str], image: str, *cmd, env=(), **kw):
    """`docker run --rm` of image with each mount as -v and env as -e."""
    args = ["docker", "run", *plat, "--rm", *[a for e in env for a in ("-e", e)]]
    args += [a for m in mounts for a in ("-v", m)]
    return host.run([*args, image, *cmd], **kw)


def _build_pybennu(host, wt: Path, out: Path, man: dict, pip: list[str], plat, image, pip_env):
    # Copied first: the build backend may write next to the sources.
    script = (
        f"cp -r {shlex.quote(str(wt.resolve()))}/src/pybennu /tmp/pyb && "
        # bennu's own `make dist`; jammy's pip cannot run the uv_build backend.
        "pip3 install -q uv && uv build -q --wheel -o /tmp/w /tmp/pyb "
        "&& cp /tmp/w/pybennu-*.whl /out/ && "
        f"chown {os.getuid()}:{os.getgid()} /out/pybennu-*.whl"
    )
    mounts = [f"{wt.resolve()}:{wt.resolve()}:ro", f"{out}:/out"]
    _docker_run(host, plat, mounts, image, "bash", "-ec", script)
    man["bennu"]["wheel"] = next(out.glob("pybennu-*.whl")).name
    logger.info(f"pybennu wheel {man['bennu']['wheel']}")
    if pip:  # new deps of the PR that the image lacks; the VMs have no index
        _build_extra_wheels(host, out, man, pip, plat, image, pip_env)


def _build_extra_wheels(host, out: Path, man: dict, pip: list[str], plat, image, pip_env):
    script = (
        f"pip3 wheel -q --no-deps -w /out/wheels {shlex.join(pip)} && "
        f"chown -R {os.getuid()}:{os.getgid()} /out/wheels"
    )
    env = [f"{k}={v}" for k, v in (pip_env or {}).items()]
    _docker_run(host, plat, [f"{out}:/out"], image, "bash", "-ec", script, env=env)
    man["bennu"]["wheels"] = sorted(p.name for p in (out / "wheels").glob("*.whl"))
    logger.info(f"extra wheels {', '.join(man['bennu']['wheels'])}")


# On arm64 the deb is repacked without its Depends line: that lists -dev packages the offline
# RTU images do not carry (only the runtime libs), so dpkg would leave bennu unconfigured. Older
# heads also have CpackConfig.cmake hard-code `Architecture: amd64` (bennu #78 fixes that) and
# dpkg on the arm64 RTUs refuses such a deb, so that repack relabels it with the build's own
# architecture; a deb that already says so (#78) keeps its Architecture. deb-name and deb-arch
# record what cpack made, for the manifest (relabel_needed) and the arm64deb board.
_RELABEL = (
    " && ls bennu-*.deb > /out/deb-name"
    " && dpkg-deb --field /out/bennu.deb Architecture > /out/deb-arch"
    ' && arch=$(dpkg --print-architecture) && fix="/^Depends:/d" '
    '&& if [ "$(cat /out/deb-arch)" != "$arch" ]; then '
    'fix="s/^Architecture:.*/Architecture: $arch/;$fix"; fi '
    "&& d=$(mktemp -d) && dpkg-deb -R /out/bennu.deb $d && "
    'sed -i "$fix" $d/DEBIAN/control '
    "&& dpkg-deb --root-owner-group -b $d /out/bennu.deb >/dev/null"
)


def _deb_cache(host, wt: Path, sha: str | None, arm64: bool) -> Path | None:
    """The folder under work/cache/ for the deb of commit `sha`, None when it cannot be reused.
    The commit covers the sources and the build image's Dockerfile. The rest of the name covers
    what else goes in: the architecture, the repack, and the site file's mirrors and layers."""
    if not sha or host.git(wt, "status", "--porcelain", capture=True).stdout.strip():
        return None  # a hand-edited tree is not its commit
    recipe = [arm64, machine.machine(), _MAKE_DEB, _RELABEL, host.site.tag() if host.site else ""]
    key = hashlib.sha256(repr(recipe).encode()).hexdigest()[:12]
    return host.s.work / "cache" / f"bennu-{sha}-{key}"


def _cache_deb(cached: Path, out: Path, names: list[str]) -> None:
    """Keep the files of a finished build, complete or not at all: a rename puts them in place."""
    cached.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=cached.parent))
    for n in names:
        shutil.copy(out / n, tmp / n, follow_symlinks=False)
    try:
        tmp.rename(cached)
    except OSError:  # another board built the same commit meanwhile
        shutil.rmtree(tmp)


def _refuse_links(out: Path) -> None:
    """The containers run the PR's own build: a link one left in out/ would name a file of this
    host."""
    if links := [str(p.relative_to(out)) for p in out.rglob("*") if p.is_symlink()]:
        raise BurgerError(f"the bennu build left a link, not a file: {', '.join(links)}")


_MAKE_DEB = (
    "git config --global --add safe.directory '*' && mkdir -p /tmp/b && cd /tmp/b && "
    "cmake -DBUILD_TESTS=OFF {wt} >/dev/null && "
    'make -j"$(nproc)" package >/dev/null && cp bennu-*.deb /out/bennu.deb'
)


def _build_deb(host, wt: Path, out: Path, repo: Path, arm64: bool, plat, image, sha) -> None:
    names = ["bennu.deb", *(["deb-name", "deb-arch"] if arm64 else [])]
    cached = _deb_cache(host, wt, sha, arm64)
    if cached and cached.is_dir():
        for n in names:
            shutil.copy(cached / n, out / n)
        logger.info("bennu.deb of {} reused from {}", sha[:10], cached)
        return
    # The worktree's .git file points into the main repo, and CMake stamps the
    # deb version with `git rev-parse --short HEAD`: mount both at their host paths.
    script = (
        _MAKE_DEB.replace("{wt}", shlex.quote(str(wt.resolve())))
        + f"{_RELABEL if arm64 else ''} && chown {os.getuid()}:{os.getgid()} /out/bennu.deb"
    )
    mounts = [f"{repo}:{repo}:ro", f"{wt.resolve()}:{wt.resolve()}:ro", f"{out}:/out"]
    _docker_run(host, plat, mounts, image, "bash", "-ec", script)
    _refuse_links(out)
    if cached:
        _cache_deb(cached, out, names)


def _record_arm64_deb(out: Path, man: dict) -> None:
    man["bennu"]["deb_file"] = (out / "deb-name").read_text().strip()
    man["bennu"]["deb_arch"] = (out / "deb-arch").read_text().strip()
    man["bennu"]["relabel_needed"] = man["bennu"]["deb_arch"] != "arm64"
    logger.info(
        f"{man['bennu']['deb_file']}: Architecture {man['bennu']['deb_arch']}, "
        f"relabel {'needed' if man['bennu']['relabel_needed'] else 'not needed'}"
    )


def _keep(built: Path, out: Path) -> None:
    """Move what the containers built into out/. A rename replaces a link, never follows it."""
    _refuse_links(built)
    for p in built.iterdir():
        if p.is_dir():
            shutil.rmtree(out / p.name, ignore_errors=True)
        p.replace(out / p.name)


def build_bennu(
    host,
    wt: Path,
    out: Path,
    man: dict,
    install: list[str],
    pip: list[str],
    arm64: bool = False,
    pip_env: dict[str, str] | None = None,
) -> None:
    """Build the round's bennu deb (and wheel) in the bennu test image. On an arm64 route the
    image and every container run are linux/arm64, so the deb is compiled natively.

    The image and the containers run the PR's own code, so they get an empty folder as /out, and
    only a finished build without links reaches out/."""
    platform = "linux/arm64" if arm64 else None
    plat = ["--platform", platform] if platform else []
    # A tag of this build's own: with a shared one, another board's build could move it between
    # two of the runs below, and a deb from that board's image would be kept for this commit.
    where = hashlib.sha256(str(out.resolve()).encode()).hexdigest()[:8]
    arch = "-arm64" if arm64 else ""
    image = f"burger-bennu-build:22.04{arch}-{out.parent.name}-{where}"
    build_dockerfile(host, wt / "docker" / "test", image, platform)
    # A failed run can leave files of root: those stay, in a folder that no build reads.
    with tempfile.TemporaryDirectory(
        prefix="bennu-build-", dir=out.parent, ignore_cleanup_errors=True
    ) as tmp:
        built = Path(tmp)
        if "pybennu" in install:
            _build_pybennu(host, wt, built, man, pip, plat, image, pip_env)
            _refuse_links(built)
        if "deb" in install:
            repo = Path(os.environ.get("BURGER_BENNU_REPO", host.s.work / "repos" / "bennu"))
            sha = man["bennu"].get("sha")
            _build_deb(host, wt, built, repo.resolve(), arm64, plat, image, sha)
            if arm64:
                _record_arm64_deb(built, man)
            dpkg = ("dpkg-deb", "-f", "/out/bennu.deb", "Version")
            ver = _docker_run(host, plat, [f"{built}:/out:ro"], image, *dpkg, capture=True)
            man["bennu"]["deb_version"] = ver.stdout.strip()
            logger.info(f"bennu.deb {man['bennu']['deb_version']}")
        _keep(built, out)


def bennu_check(host, wt: Path) -> None:
    """bennu's own docker harness (build, smoke, ctest, pytest, gotest) on the
    build's bennu PR: the coverage for pybennu and gobennu, which waterway never
    runs."""
    if host.site:  # run.sh builds its image only when the tag is missing: give it ours
        build_dockerfile(host, wt / "docker" / "test", "bennu-verify:22.04-lint")
    run_sh = wt / "docker" / "test" / "run.sh"
    host.run(["bash", run_sh, "-s", wt, "build", "smoke", "ctest", "pytest", "gotest"])
