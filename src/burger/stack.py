"""The burger stack: one layer per run step, drawn in half-block pixels over the live view.

Pure frame math like spin.py, with no rich import. A step's layer hovers at the top of
the box while the step runs and falls onto the stack when it finishes. While build
runs, the patty sizzles on a grill and flips now and then; the grill sinks away as it
drops. After build, ketchup and mustard bottles come down, stop above the patty and
sauce it. A failed run burns the whole burger. Every animation reads the clock against
the step times RunView keeps, so the run never waits on it.
"""

from burger.spin import _COLOR as BURGER
from burger.spin import half_block

W, H = 18, 20  # pixels; a cell holds two pixel rows, so the art is 18 x 10 cells

# The buns, lettuce and patty of spin's icon, plus the rest; all exact xterm-256 colors.
COLOR = BURGER | {
    "Y": "#ffd700",  # cheese
    "R": "#d75f5f",  # tomato
    "K": "#d70000",  # ketchup
    "M": "#d7af00",  # mustard
    "W": "#ffffff",  # bottle label and cap
    "E": "#ff5f00",  # ember
    "F": "#949494",  # smoke
    "Q": "#ffaf00",  # flame at the coals
    "Z": "#af0000",  # flame tip and dim coal
    "H": "#262626",  # grill marks
    "I": "#8a8a8a",  # grate
    "C": "#4e4e4e",  # kettle
    "L": "#767676",  # kettle shine
    "N": "#121212",  # inside the kettle, behind the flames
}
# What each pixel turns into once the run fails: char, darkest on the patty.
BURNT = {k: "#1c1c1c" for k in "PGRKMH"} | {k: "#3a3a3a" for k in "DBSY"}
BURNT_ICON = [("▀", "#3a3a3a on #1c1c1c"), ("▀", "#1c1c1c on #121212")] * 2

# Each run step's layer, top pixel row first, bottom of the burger first.
LAYERS = {
    "sync": (" DDDDDDDDDDDDDDDD ", "  DDDDDDDDDDDDDD  "),
    "build": (" PPPPPPPPPPPPPPPP ", "PPPPPPPPPPPPPPPPPP", " PPPPPPPPPPPPPPPP "),
    "install": ("YYYYYYYYYYYYYYYYYY",),
    "up": ("G G G G G G G G G ", "GGGGGGGGGGGGGGGGGG"),
    "scorch": (" RRRRRRR  RRRRRRR ",),
    "verify": (
        "     BBBBBBBB     ",
        "   BBSBBBBSBBBB   ",
        " BBBBBBSBBBBBSBBB ",
        "BBBBBBBBBBBBBBBBBB",
    ),
}
# The patty after its first flip, seared on the grill, and edge-on as it flips.
GRILLED = (" PPPPPPPPPPPPPPPP ", "PPPHPPPPHPPPPHPPPP", " PHPPPPHPPPPHPPPP ")
EDGE = ("", "PPPPPPPPPPPPPPPPPP")
# The kettle grill under the hovering patty: the grate, the dark room for the flames,
# the coals and the bowl on its legs. Flames come up in tongues of TONGUE columns; a tongue's
# height is its profile plus a jitter that changes every flicker.
GRATE = 4  # pixel row, just under the patty as it rests on its bob
COALS = GRATE + 6
GRILL = (  # from the grate row down; the grate goes on over the flames
    "",
    "NNNNNNNNNNNNNNNNNN",
    "NNNNNNNNNNNNNNNNNN",
    "NNNNNNNNNNNNNNNNNN",
    "NNNNNNNNNNNNNNNNNN",
    "NNNNNNNNNNNNNNNNNN",
    "CEZEEZEEZEZEEZEEZC",
    " CLLCCCCCCCCCCCCC ",
    "  CLCCCCCCCCCCCC  ",
    "    CCCCCCCCCC    ",
    "    C   CC   C    ",
    "   C    CC    C   ",
)
TONGUE = (1, 3, 5, 6, 4, 2)
JITTER = (0, 1, -1, 1, 0, -2, 1, 0, -1)
BOTTLE = ("XXXX", "XXXX", "XWWX", "XXXX", " XX ", " WW ")  # upside down, nozzle last
BOTTLES = ((3, "K"), (11, "M"))  # left column, sauce

# Seconds, all exact in binary so tests can land on a boundary: a layer's fall, a hover
# bob, a drip, a smoke puff's rise, the bottles' one visit (in, spray, out), the grill's
# rise, a flame flicker, the time between flips, and a flip.
DROP, BOB, DRIP, PUFF = 0.5, 0.5, 0.25, 1.25
RISE, FLICKER, FLIP, FLIPPING = 0.5, 0.25, 4.0, 0.5
SAUCE_IN, SAUCE_SPRAY, SAUCE_OUT = 0.5, 2.25, 0.5
VISIT = SAUCE_IN + SAUCE_SPRAY + SAUCE_OUT


def _finished(st) -> float:
    return st["began"] + st["secs"]


def _layer_y(st, floor: int, now: float) -> int | None:
    """Top pixel row of a step's layer: hovering, falling or at rest on `floor`."""
    if st["state"] == "running":
        return int(now / BOB) % 2
    if st["state"] == "FAIL":
        return floor  # lands at once: the run is over
    if st["state"] == "ok":
        k = min(1.0, max(0.0, (now - _finished(st)) / DROP))
        return round(floor * k * k)  # falls faster as it goes
    return None


def _placed(steps, now: float) -> list[tuple[str, int, int]]:
    """(step, top row now, top row at rest) for each layer to draw, bottom of the burger first."""
    out, floor = [], H
    for name in (n for n in LAYERS if n in steps):
        floor -= len(LAYERS[name])
        y = _layer_y(steps[name], floor, now)
        if y is not None:
            out.append((name, y, floor))
    return out


class _Canvas:
    def __init__(self, burnt: bool):
        self.px: list[list[str | None]] = [[None] * W for _ in range(H)]
        self.burnt = burnt

    def paint(self, x: int, y: int, key: str) -> None:
        if 0 <= y < H:  # bottles and smoke start above the box, the grill below it
            self.px[y][x] = (BURNT.get(key) if self.burnt else None) or COLOR[key]

    def art(self, x: int, y: int, rows, sub: str = "") -> None:
        for dy, row in enumerate(rows):
            for dx, key in enumerate(row):
                if key != " ":
                    self.paint(x + dx, y + dy, sub if key == "X" else key)

    def cells(self) -> list[list[tuple[str, str] | None]]:
        return [[self._cell(x, y) for x in range(W)] for y in range(0, H, 2)]

    def _cell(self, x: int, y: int) -> tuple[str, str] | None:
        top, bottom = self.px[y][x], self.px[y + 1][x]
        return half_block(top, bottom) if top or bottom else None


def _sauce_t(steps, now: float) -> float | None:
    """Seconds since the patty landed, or None before build is done."""
    build = steps.get("build")
    if not build or build["state"] != "ok":
        return None
    return now - _finished(build) - DROP


def _sauce(c: _Canvas, py: int, t: float) -> None:
    """Ketchup spreads in from the left and mustard from the right along the patty top."""
    reveal = min(1.0, max(0.0, (t - SAUCE_IN) / SAUCE_SPRAY)) * W
    for x in range(W):
        if c.px[py][x] is None:
            continue
        if x % 3 == 0 and x < reveal:
            c.paint(x, py, "K")
        elif x % 3 == 1 and x >= W - reveal:
            c.paint(x, py, "M")


def _bottles(c: _Canvas, py: int, t: float, now: float) -> None:
    """Both bottles come down, stop two pixels above the patty, drip, and go back up."""
    rest = py - 2 - len(BOTTLE)
    # 1 = out of sight above the box, 0 = stopped: down on the way in, up on the way out
    k = max(0.0, 1 - t / SAUCE_IN, (t - SAUCE_IN - SAUCE_SPRAY) / SAUCE_OUT)
    top = rest - round(k * (rest + len(BOTTLE)))
    drip = int(now / DRIP) % 2
    for x, sauce in BOTTLES:
        c.art(x, top, BOTTLE, sauce)
        if top == rest:  # stopped: a drop falls from the nozzle
            c.paint(x + 1 + drip, py - 2 + drip, sauce)


def _smoke(c: _Canvas, top: int, now: float) -> None:
    for k, x in enumerate((6, 9, 12)):
        rise = int(((now / PUFF + k / 3) % 1) * 5)
        c.paint(x, top - 1 - rise, "F")


def _grill_dy(steps, now: float) -> int | None:
    """Pixel rows the grill sits below its place, or None with no build to grill. It rises
    from the bottom of the box once the bun has landed and sinks back out as the patty
    drops, behind the stack both ways."""
    st = steps.get("build")
    if not st or st["state"] not in ("running", "ok"):
        return None
    if st["state"] == "running":
        return round((H - GRATE) * (1 - min(1.0, (now - st["began"] - DROP) / RISE)))
    return round((H - GRATE) * (now - _finished(st)) / DROP)


def _grill(c: _Canvas, dy: int, now: float) -> None:
    """Tongues of flame over the coals in a dark kettle: red at the tip, then orange, then
    yellow. The grate goes on last; the tips lick up past it when the patty bobs up."""
    tick = int(now / FLICKER)
    c.art(0, GRATE + dy, GRILL)
    for x in range(W):
        u = x + tick % 2  # the tongues sway a column each flicker
        h = TONGUE[u % len(TONGUE)] + JITTER[(u // len(TONGUE) * 4 + tick) % len(JITTER)]
        for d in range(h):
            c.paint(x, COALS + dy - h + d, "ZEQ"[min(d, 2)])
    c.art(0, GRATE + dy, ("I" * W,))


def _patty(st, now: float):
    """The patty's rows: plain until its first flip, seared after, edge-on while it flips."""
    t = (now if st["state"] == "running" else _finished(st)) - st["began"]
    flips = int(t / FLIP)
    if st["state"] == "running" and flips and t % FLIP < FLIPPING:
        return EDGE
    return GRILLED if flips else LAYERS["build"]


def frame(steps, now: float) -> list[list[tuple[str, str] | None]]:
    """The stack at `now`: H/2 rows of W cells, (char, style) or None where the box is clear."""
    burnt = any(st["state"] == "FAIL" for st in steps.values())
    c = _Canvas(burnt)
    placed = _placed(steps, now)
    dy = _grill_dy(steps, now)
    if dy is not None:
        _grill(c, dy, now)
    for name, y, _ in placed:
        c.art(0, y, _patty(steps[name], now) if name == "build" else LAYERS[name])
        if steps[name]["state"] == "FAIL":
            for x in (4, 9, 14):
                if c.px[y][x]:  # embers on the layer that failed, not in its gaps
                    c.px[y][x] = COLOR["E"]
    _condiments(c, steps, placed, now)
    if burnt:
        _smoke(c, min(y for _, y, _ in placed), now)
    return c.cells()


def _condiments(c: _Canvas, steps, placed, now: float) -> None:
    """Once build is done: the sauce on the patty and, unless the run burnt, the bottles."""
    t = _sauce_t(steps, now)
    if t is None:
        return
    y, rest = next((y, rest) for name, y, rest in placed if name == "build")
    _sauce(c, y, t)
    if not c.burnt:  # placed from where the patty rests: out of sight before and after
        _bottles(c, rest, t, now)


def status(steps, now: float) -> tuple[str, str]:
    """(mood, words) for the line under the stack: idle, running, burnt or done."""
    done = sum(st["state"] == "ok" for st in steps.values())
    for name, st in steps.items():
        if st["state"] == "FAIL":
            return "burnt", f"burnt · {name} failed"
    if done == len(steps):
        return "done", "order up"
    words = f"{done} of {len(steps)}"
    running = [n for n, st in steps.items() if st["state"] == "running"]
    if not running:
        return "idle", words
    t = _sauce_t(steps, now)
    sauce = " · sauce" if t is not None and 0 <= t < VISIT else ""
    grill = " · grill" if running[0] == "build" else ""
    return "running", f"{words} · {running[0]}{sauce}{grill}"
