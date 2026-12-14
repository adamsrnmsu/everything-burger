import os
import sys
import time
from collections import deque
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path

import pyfiglet
from loguru import logger
from rich.cells import cell_len
from rich.console import Console
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text

from burger import spin, stack
from burger.checks import Row

# Optional truecolor ASCII art (scripts/make_mascot.py), shipped as package data so
# nothing extra is installed to draw it. Without the file, the banner is the figlet.
_MASCOT_FILE = files("burger") / "assets" / "mascot.ans"
MASCOT = Text.from_ansi(_MASCOT_FILE.read_text()) if _MASCOT_FILE.is_file() else None

_STYLE = {
    "ok": "green",
    "FAIL": "red",
    "WARN": "yellow",
    "advisory-FAIL": "yellow",
    "skipped": "dim",
}


def _banner_lines(console: Console) -> list[Text]:
    """The figlet BURGER over the mascot, one Text per line."""
    figlet = pyfiglet.figlet_format("BURGER", font="standard").rstrip("\n").split("\n")
    lines = [Text(x, style="bold red") for x in figlet]
    if MASCOT is not None:
        lines += MASCOT.split("\n")
    return lines


def _cells(console: Console, line: Text) -> list[tuple]:
    return [(ch, line.get_style_at_offset(console, i)) for i, ch in enumerate(line.plain)]


def _assemble(row: list[tuple]) -> Text:
    text = Text.assemble(*row)
    text.rstrip()  # in place
    return text


SPIN_STEPS, SPIN_SECS = 24, 1.2  # one turn of the banner


def banner(console: Console, sleep=time.sleep) -> None:
    """The banner; on a live terminal big enough to hold it, it turns once first."""
    lines = _banner_lines(console)
    fits = console.height > len(lines) and console.width >= max(x.cell_len for x in lines)
    if interactive(console) and fits:
        cells = [_cells(console, line) for line in lines]
        with Live(console=console, transient=True, auto_refresh=False) as live:
            for angle in spin.angles(SPIN_STEPS):
                frame = spin.turn(cells, angle)
                live.update(Text("\n").join(_assemble(row) for row in frame), refresh=True)
                sleep(SPIN_SECS / SPIN_STEPS)
    console.print(Text("\n").join(lines))


def results_table(rows: list[Row]) -> Table:
    table = Table("item", "check", "result", "reason")
    for r in rows:
        table.add_row(
            Text(r.item),
            Text(r.check),
            Text(r.verdict, style=_STYLE.get(r.verdict, "")),
            Text(r.reason),
        )
    return table


# Console lines: time, one icon, the message. burger.log keeps loguru's full format.
_ICON = {
    "DEBUG": "<dim>·</dim>",
    "SUCCESS": "<green>✓</green>",
    "WARNING": "<yellow>!</yellow>",
    "ERROR": "<red>✗</red>",
    "CRITICAL": "<red>✗</red>",
}


def _console_format(record) -> str:
    icon = _ICON.get(record["level"].name, "<blue>•</blue>")
    return "<dim>{time:HH:mm:ss}</dim> " + icon + " {message}\n{exception}"


def mmss(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m}:{s:02d}"


def stays_swapped(names: str) -> str:
    return f"{names} {'stay' if ' and ' in names else 'stays'} swapped"


def _counts(rows: list[Row]) -> Text:
    counts = Text()
    for verdict, style in (("ok", "green"), ("FAIL", "red"), ("WARN", "yellow")):
        n = sum(r.verdict == verdict for r in rows)
        if n or verdict != "WARN":  # no yellow at all unless something warned
            counts.append(f"{n} {verdict}   ", style=f"bold {style}" if n else "dim")
    return counts


def _report_line(name: str, report, left_up, swapped: str) -> str:
    tail = f"report: {report}"
    if left_up is not None:
        tail += "   experiment left up" if left_up else "   experiment brought down"
        if left_up and swapped:
            tail += f"; {stays_swapped(swapped)} until ./burger down {name}"
    return tail


def summary_panel(
    name: str, rows: list[Row], report, timings=None, left_up=None, swapped: str = ""
) -> Panel:
    """The end of a run in one box: verdict counts, time per step, report, and
    whether the experiment is still up (`swapped` names the containers on the board's own build)."""
    lines = [_counts(rows)]
    if timings:
        steps = " · ".join(f"{k} {mmss(v)}" for k, v in timings.items())
        lines.append(Text(f"{steps}   total {mmss(sum(timings.values()))}", style="dim"))
    lines.append(Text(_report_line(name, report, left_up, swapped)))
    bad = any(r.verdict == "FAIL" for r in rows)
    return Panel(Text("\n").join(lines), title=name, title_align="left",
                 border_style="red" if bad else "green", expand=False)  # fmt: skip


_MARK = {"pending": ("·", "dim"), "ok": ("✓", "green"), "FAIL": ("✗", "red")}


def burger_icon(now: float) -> Text:
    """The spinning burger status icon: the tumble frame showing at `now`."""
    return Text.assemble(*spin.icon(now))


class RunView:
    """The panes of ./burger run: step progress on top, a log tail below, and under it the
    raw output of the commands burger runs (docker builds), once one has printed a line."""

    def __init__(self, steps, tail: int = 50, clock=time.monotonic):
        self.steps = {n: {"state": "pending", "began": 0.0, "secs": 0.0} for n in steps}
        self.lines: deque[str] = deque(maxlen=tail)
        self.output: deque[str] = deque(maxlen=tail)
        self.clock = clock
        self.settled = False

    def start(self, name: str) -> None:
        self.steps[name].update(state="running", began=self.clock())

    def finish(self, name: str, ok: bool = True) -> None:
        st = self.steps[name]
        st.update(state="ok" if ok else "FAIL", secs=self.clock() - st["began"])

    def log(self, msg: str) -> None:
        self.lines.extend(msg.rstrip("\n").split("\n"))

    def out(self, line: str) -> None:
        self.output.append(line.rstrip("\n"))

    def settle(self) -> None:
        """From now on draw the stack as it ends: every layer down, the bottles gone. The
        view stops right after the last step, so this is the frame left on the screen."""
        self.settled = True

    def stack_now(self) -> float:
        return self.clock() + (SETTLE if self.settled else 0.0)

    def _mark(self, state: str, now: float) -> Text:
        if state == "running":
            return burger_icon(now)
        icon, style = _MARK[state]
        return Text(icon, style=style)

    def __rich_console__(self, console, options):
        table = Table.grid(padding=(0, 2))
        now = self.clock()
        for name, st in self.steps.items():
            secs = now - st["began"] if st["state"] == "running" else st["secs"]
            table.add_row(
                self._mark(st["state"], now), name, mmss(secs) if st["state"] != "pending" else ""
            )
        panes = [("log", self.lines)] + ([("output", self.output)] if self.output else [])
        # a pane crops from the bottom, so each shows only as many lines as fit its share
        room = max(1, (console.height - len(self.steps) - 2) // len(panes) - 2)
        layout = Layout()
        steps = Layout(Panel(table, title="steps", title_align="left"), size=len(self.steps) + 2)
        layout.split_column(steps, *(Layout(_pane(t, ls, room)) for t, ls in panes))
        lines = console.render_lines(layout, options)
        top = len(self.steps) + 3  # under the steps pane and the top border of the pane below
        x0 = options.max_width - BOX_W - 2
        if x0 >= MIN_LOG and len(lines) > top + BOX_ROWS:
            for r, cells in enumerate(_box(self.steps, self.stack_now())):
                lines[top + r] = _stamp(lines[top + r], x0, cells)
        for line in lines:
            yield from line
            yield Segment.line()


# The burger stack box over the right of the panes: the art with a clear cell each side,
# the status line, and a border. Where the art is clear, the log shows through, dimmed.
BOX_W = stack.W + 16
BOX_ROWS = stack.H // 2 + 3
MIN_LOG = 40  # columns the panes keep left of the box; a narrower terminal gets no box
SETTLE = 60.0  # seconds ahead a settled stack is drawn: past every drop and the sauce
_EDGE = "grey42"
_SEE_THROUGH = Style(dim=True)
_PANE_EDGES = "─│╭╮╰╯"  # pane borders do not show through: they would cut across the art


def _box(steps, now: float) -> list[list[tuple[str, str] | None]]:
    inner = BOX_W - 2
    pad = (inner - stack.W) // 2
    rule = [("─", _EDGE)] * inner
    rows = [[("╭", _EDGE), *rule, ("╮", _EDGE)]]
    for art in stack.frame(steps, now):
        rows.append(
            [("│", _EDGE), *[None] * pad, *art, *[None] * (inner - pad - stack.W), ("│", _EDGE)]
        )
    rows.append([("│", _EDGE), *_status(steps, now, inner), ("│", _EDGE)])
    rows.append([("╰", _EDGE), *rule, ("╯", _EDGE)])
    return rows


def _status(steps, now: float, width: int) -> list[tuple[str, str]]:
    """The line under the stack, led by the tumbling burger while a step runs."""
    mood, words = stack.status(steps, now)
    lead = {"running": spin.icon(now), "burnt": stack.BURNT_ICON}.get(mood, [])
    style = {"burnt": "red", "done": "green"}.get(mood, "")
    cells = [(" ", ""), *lead, *([(" ", "")] if lead else []), *((ch, style) for ch in words)]
    return (cells + [(" ", "")] * width)[:width]


def _stamp(line: list[Segment], x0: int, cells) -> list[Segment]:
    """`line` with `cells` drawn from column x0: a cell of None shows what was there, dimmed."""
    before, under, after = Segment.divide(
        line, [x0, x0 + len(cells), Segment.get_line_length(line)]
    )
    # ponytail: a wide character under the box shows as blanks; fine for a log tail
    behind = [
        (" " if cell_len(ch) != 1 or ch in _PANE_EDGES else ch, seg.style)
        for seg in under
        for ch in seg.text
        for _ in range(cell_len(ch))
    ]
    mid = [
        Segment(c[0], Style.parse(c[1]))
        if c
        else Segment(behind[i][0], (behind[i][1] or Style()) + _SEE_THROUGH)
        for i, c in enumerate(cells)
    ]
    return [*before, *mid, *after]


def _pane(title: str, lines, room: int) -> Panel:
    text = Text("\n").join(Text.from_ansi(x) for x in list(lines)[-room:])
    return Panel(text, title=title, title_align="left")


_view: RunView | None = None


def is_live() -> bool:
    """Whether ./burger run's live view is on screen."""
    return _view is not None


def output(line: str) -> None:
    """One line of a command's raw output, into the live view's output pane."""
    if _view:
        _view.out(line)


def interactive(console: Console) -> bool:
    """A real terminal that wants fancy output: not piped, not dumb, not NO_COLOR, not CI."""
    return (console.is_terminal and not console.is_dumb_terminal
            and not os.environ.get("NO_COLOR") and not os.environ.get("CI"))  # fmt: skip


@contextmanager
def run_view(console: Console, steps):
    """Yield a RunView, live on a terminal, or None (today's plain lines) elsewhere."""
    global _view
    if not interactive(console):
        yield None
        return
    _view = RunView(steps)
    try:
        with Live(_view, console=console, refresh_per_second=1 / spin.INTERVAL):
            try:
                yield _view
            finally:
                _view.settle()  # Live draws once more on the way out: the burger as it ended
    finally:
        _view = None


def setup_logging(work_dir: Path | None, verbose: bool) -> None:
    logger.remove()
    # sys.stderr looked up per message, so a live spinner's redirect keeps log lines above it
    logger.add(
        lambda m: _view.log(m) if _view else sys.stderr.write(m),
        level="DEBUG" if verbose else "INFO",
        format=_console_format,
        colorize=sys.stderr.isatty(),
    )
    if work_dir:
        logger.add(Path(work_dir) / "burger.log", level="DEBUG")


class BurgerStatus:
    """One live status line led by the spinning burger (rich's status, minus the dots)."""

    def __init__(self, clock=time.monotonic):
        self.text = Text()
        self.clock = clock

    def update(self, text: Text) -> None:
        self.text = text

    def __rich__(self) -> Text:
        return Text.assemble(burger_icon(self.clock()), " ", self.text)


@contextmanager
def burger_status(console: Console):
    """Yield a BurgerStatus shown live on `console` until the block ends, then cleared."""
    status = BurgerStatus()
    with Live(status, console=console, refresh_per_second=1 / spin.INTERVAL, transient=True):
        yield status


@contextmanager
def spinner(fallback=logger.info):
    """Yield say(msg, *args) for a loop that would print a line per pass. On a
    terminal it is one live status line (the text also goes to the log file at
    debug); elsewhere each call goes to `fallback`."""
    if _view:  # the two-pane view is the live display; the text lands in its log pane
        yield lambda msg, *args: logger.info(msg, *args)
        return
    if not sys.stderr.isatty():
        yield fallback
        return
    with burger_status(Console(stderr=True)) as status:

        def say(msg, *args):
            logger.debug(msg, *args)
            status.update(Text(msg.format(*args)))

        yield say
