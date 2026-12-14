"""The spinning burger: a tumbling burger icon for waits and a banner that turns.

Pure frame math with no rich import, so it is tested without a terminal. A cell
is a (character, style) pair; burger.ui assembles cells into rich Text.
"""

import math

# Colors of the little burger, one pixel per half of a terminal cell. Each is an exact
# xterm-256 color, so a terminal without truecolor (limactl shell sends no COLORTERM)
# shows the same burger and not the nearest match (a brown patty went olive).
_COLOR = {
    "B": "#d7af5f",  # top bun
    "S": "#ffd7af",  # sesame seed
    "G": "#5faf00",  # lettuce
    "P": "#5f0000",  # patty
    "D": "#af875f",  # bottom bun
}

# Each frame is two pixel rows of four pixels ("." is empty): the burger tumbles
# forward, upright, its seeded top, upside down, then its plain bottom.
_TUMBLE = (
    (".BB.", "GPPG"),
    ("BSBS", "SBSB"),
    ("GPPG", ".BB."),
    ("DDDD", "DDDD"),
)

INTERVAL = 0.15  # seconds per tumble frame


def _cell(top: str, bottom: str) -> tuple[str, str]:
    return half_block(_COLOR.get(top), _COLOR.get(bottom))


def half_block(fg: str | None, bg: str | None) -> tuple[str, str]:
    """Two stacked pixels (colors or None) in one cell: an upper half block, colored on both."""
    if fg and bg:
        return "▀", f"{fg} on {bg}"
    if fg:
        return "▀", fg
    if bg:
        return "▄", bg
    return " ", ""


def _frame(rows: tuple[str, str]) -> list[tuple[str, str]]:
    return [_cell(t, b) for t, b in zip(*rows, strict=True)]


FRAMES = [_frame(rows) for rows in _TUMBLE]


def icon(now: float) -> list[tuple[str, str]]:
    """The tumble frame showing at time `now` (seconds, any clock)."""
    return FRAMES[int(now / INTERVAL) % len(FRAMES)]


# What a glyph looks like from behind, once the banner has turned past edge-on.
_MIRROR = dict(zip("/\\()<>[]{}▌▐", "\\/)(><][}{▐▌", strict=True))


def turn(lines: list[list[tuple]], angle: float) -> list[list[tuple]]:
    """`lines` of cells turned `angle` radians about the block's vertical center axis.

    Columns squeeze toward the axis by cos(angle); past a quarter turn the art
    shows its back, mirrored. Every line keeps the block's width so a frame does
    not jitter; blanks are (" ", "")."""
    width = max((len(line) for line in lines), default=0)
    axis = (width - 1) / 2
    squeeze = math.cos(angle)
    back = squeeze < 0
    out = []
    for line in lines:
        row = []
        for x in range(width):
            row.append(_source(line, x, axis, squeeze, back))
        out.append(row)
    return out


def _source(line, x: int, axis: float, squeeze: float, back: bool) -> tuple:
    """The cell of `line` that lands on column `x` after the squeeze."""
    if abs(squeeze) < 1e-6:  # edge-on: nothing shows
        return " ", ""
    src = round(axis + (x - axis) / squeeze)
    if not 0 <= src < len(line):
        return " ", ""
    ch, style = line[src]
    return (_MIRROR.get(ch, ch), style) if back else (ch, style)


def angles(steps: int) -> list[float]:
    """One full turn in `steps` frames, ending face-on again."""
    return [2 * math.pi * (i + 1) / steps for i in range(steps)]
