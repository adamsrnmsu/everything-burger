"""Remove what burger's builds leave behind: superseded images and long-unused build cache.

Never forced, so docker itself refuses an image that a container still uses."""

import json
import re
from datetime import datetime, timedelta, timezone

from loguru import logger

from burger.config import BurgerError, Settings
from burger.site import BUILT_LABEL

# Build cache is shared by every project on the host, so only what no build has used for
# this long goes.
CACHE_HOURS = 168
# The tags burger builds per commit or per site file. A tag of any other shape is not
# burger's to remove, and a burger-bennu-build tag is fixed: the board's next build reuses it.
_SWAP = re.compile(
    r"burger/(?P<name>minimega|minimega-base|phenix):(?P<sha>[0-9a-f]{12})(-[0-9a-f]+|-stock)?"
)
_SITE = re.compile(r"burger-site/[^/:]+:(?P<tag>[0-9a-f]{12})")


def _lines(host, *cmd) -> list[str]:
    return host.run(["docker", *cmd], capture=True).stdout.splitlines()


def _in_use(host) -> set[str]:
    """The id and the name of each image a container uses, running or stopped."""
    ctrs = _lines(host, "ps", "-aq", "--no-trunc")
    if not ctrs:
        return set()
    return set(
        " ".join(_lines(host, "inspect", "-f", "{{.Image}} {{.Config.Image}}", *ctrs)).split()
    )


def _synced(s: Settings) -> set[tuple[str, str]]:
    """(minimega or phenix, sha12) of each switchboard's last sync. sync writes the commit
    before build makes the image, so a build running beside this is covered too."""
    out = set()
    for path in sorted(s.work.glob("*/manifest.json")):
        try:
            man = json.loads(path.read_text())
        except (OSError, ValueError) as e:  # what it needs is unknown: remove nothing
            raise BurgerError(f"cannot read {path}, so no image was removed: {e}") from None
        out |= {(k, man[k]["sha"][:12]) for k in ("minimega", "phenix") if man.get(k)}
    return out


def _superseded(host, s: Settings, say) -> list[tuple[str, str]]:
    """(name or id, size) of each image to remove; `say` hears why a candidate is kept."""
    used, synced, stale = _in_use(host), _synced(s), []
    fmt = "{{.Repository}}:{{.Tag}}\t{{.ID}}\t{{.Size}}"
    for line in _lines(host, "image", "ls", "--no-trunc", "--format", fmt):
        name, id_, size = line.split("\t")
        swap, site = _SWAP.fullmatch(name), _SITE.fullmatch(name)
        # Without a site file nothing says which site image is current: leave them all.
        if not swap and not (site and host.site and site["tag"] != host.site.tag()):
            continue
        if used & {name, id_}:
            say(f"keep {name}: a container uses it")
        elif swap and (swap["name"].removesuffix("-base"), swap["sha"]) in synced:
            say(f"keep {name}: a synced switchboard needs it")
        else:
            stale.append((name, size))
    # A rebuild of a fixed tag leaves the old image without a name; the label says it is ours.
    dangling = ("--filter", "dangling=true", "--filter", f"label={BUILT_LABEL}")
    for line in _lines(
        host, "image", "ls", "--no-trunc", *dangling, "--format", "{{.ID}}\t{{.Size}}"
    ):
        id_, size = line.split("\t")
        if id_ not in used:
            stale.append((id_, size))
    return stale


def _list_cache(host, say, now: datetime) -> None:
    """The records the prune would take: docker has no dry run of its own for it."""
    cutoff = (now - timedelta(hours=CACHE_HOURS)).strftime("%Y-%m-%d %H:%M:%S")
    got = "".join(_lines(host, "system", "df", "-v", "--format", "{{json .BuildCache}}"))
    old = [
        r
        for r in json.loads(got or "[]") or []
        if r["LastUsedAt"][:19] < cutoff  # docker prints UTC
        and "true" not in (r["InUse"], r["Shared"])
        and r["CacheType"] not in ("internal", "frontend")
    ]
    say(f"would prune {len(old)} build cache records, of any project, unused for {CACHE_HOURS}h")
    for r in old:
        say(f"  {r['Size']}  last used {r['LastUsedAt'][:10]}  {r['Description']}")


def _prune_cache(host, say) -> int:
    cmd = ["docker", "builder", "prune", "--force", "--filter", f"until={CACHE_HOURS}h"]
    res = host.run(cmd, check=False, capture=True)
    if res.returncode:
        say(f"could not prune the build cache: {res.stderr.strip()}")
        return 1
    freed = re.search(r"Total.*?:\s*(\S+)", res.stdout)
    say(f"build cache unused for {CACHE_HOURS}h: freed {freed[1] if freed else 'nothing'}")
    return 0


def clean(host, s: Settings, dry_run: bool, say, now: datetime | None = None) -> int:
    """Remove burger's superseded images, then prune old build cache; 1 if docker refused any."""
    stale = _superseded(host, s, say)
    if dry_run:
        for name, size in stale:
            say(f"would remove {name} ({size})")
        _list_cache(host, say, now or datetime.now(timezone.utc))
        return 0
    failed = 0
    for name, size in stale:
        res = host.run(["docker", "image", "rm", name], check=False, capture=True)
        if res.returncode:
            failed = 1
            say(f"could not remove {name}: {res.stderr.strip()}")
        else:
            say(f"removed {name} ({size})")
    return _prune_cache(host, say) | failed


def after_down(host, s: Settings) -> None:
    """clean at the end of `down`: the experiment is gone, so a problem here is only a warning."""
    try:
        clean(host, s, False, logger.info)
    except BurgerError as e:
        logger.warning("old images and build cache not cleaned: {}", e)
