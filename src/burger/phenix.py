"""Run a board on a sceptre-phenix PR or branch: build its image, swap the compose service.
swap.py swaps it, as it does minimega."""

import hashlib
from pathlib import Path

from loguru import logger

from burger.checks import Row
from burger.config import Settings
from burger.site import build_dockerfile, image_exists, retarget_first_from
from burger.swap import Swap, short

DOCKERFILE = "docker/Dockerfile.burger"


def image_tag(sha: str, mm_image: str | None) -> str:
    """burger/phenix:<sha12>-<12 hex of the minimega image's tag>, or -stock: one commit built
    over two minimegas is two phēnixes."""
    return f"burger/phenix:{sha[:12]}-" + (
        hashlib.sha256(mm_image.encode()).hexdigest()[:12] if mm_image else "stock"
    )


def build_image(host, wt: Path, sha: str, mm_image: str | None, sed: str | None) -> str:
    """Build the worktree's docker/Dockerfile into an image; the tag. The route's `sed` script
    (arm64: x86 downloads and checksums) is applied first, then the first FROM, the minimega
    stage, is pointed at the board's minimega so the image installs that minimega's bindings."""
    tag = image_tag(sha, mm_image)
    if image_exists(host, tag):
        logger.info("phenix image {} already built", tag)
        return tag
    src = wt / "docker" / "Dockerfile"
    text = host.run(["sed", "-f", sed, src], capture=True).stdout if sed else src.read_text()
    if mm_image:
        text = retarget_first_from(text, mm_image)
    (wt / DOCKERFILE).write_text(text)
    build_dockerfile(host, wt, tag, dockerfile=DOCKERFILE, build_args=(f"PHENIX_COMMIT={sha}",))
    return tag


# A recreated phēnix has neither burger's apps nor its minimega.py: install swaps it first.
SWAP = Swap(
    "phenix",
    "phēnix",
    "BURGER_PHENIX_CONTAINER",
    "would restart it under them",
    lambda s: s.ctr,
    lambda sha: image_tag(sha, None),
)
ensure, restore = SWAP.ensure, SWAP.restore
running_sha, running_image = SWAP.running_sha, SWAP.running_image


def rows(host, s: Settings, man: dict, board: str) -> list[Row]:
    """verify's proof of which phēnix ran: the container's commit and image."""
    check = "phenix container"
    if not s.ctr:
        return [Row("-", check, "skipped", "BURGER_PHENIX_CONTAINER is empty", [])]
    px = man.get("phenix") or {}
    have, want = running_sha(host, s), px.get("sha")
    reason = ""
    if have != want or (px.get("image") and running_image(host, s) != px["image"]):
        reason = (
            f"the container runs {short(running_image(host, s))}, want "
            f"{short(px.get('image') or want)}; burger install {board}"
        )
    return [Row("-", check, "FAIL" if reason else "ok", reason, [])]
