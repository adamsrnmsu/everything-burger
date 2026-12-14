import pytest
from rich.console import Console
from rich.segment import Segment

from burger import ui

STEPS = ("sync", "build", "up")


def test_step_states_and_elapsed():
    t = iter([0.0, 5.0, 5.0, 9.0, 12.0])
    v = ui.RunView(STEPS, clock=lambda: next(t))
    assert {s["state"] for s in v.steps.values()} == {"pending"}
    v.start("sync")  # t=0
    v.finish("sync")  # t=5
    v.start("build")  # t=5
    v.finish("build", False)  # t=9
    assert v.steps["sync"] | {} == {"state": "ok", "began": 0.0, "secs": 5.0}
    assert v.steps["build"]["state"] == "FAIL" and v.steps["build"]["secs"] == 4.0
    assert v.steps["up"]["state"] == "pending"


def test_log_tail_keeps_the_last_lines():
    v = ui.RunView(STEPS, tail=2)
    v.log("a\nb\n")
    v.log("c\n")
    assert list(v.lines) == ["b", "c"]


def test_falls_back_off_a_terminal(monkeypatch):
    plain = Console(force_terminal=False)
    with ui.run_view(plain, STEPS) as view:
        assert view is None
    tty = Console(force_terminal=True, width=60)
    monkeypatch.setenv("CI", "1")
    assert not ui.interactive(tty)
    monkeypatch.delenv("CI")
    monkeypatch.setenv("NO_COLOR", "1")
    assert not ui.interactive(tty)
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert not ui.interactive(Console(force_terminal=True))


def test_live_view_renders_both_panes(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    con = Console(force_terminal=True, width=60, height=24, record=True)
    with ui.run_view(con, STEPS) as view:
        view.start("sync")
        view.log("hello from the log")
        assert ui._view is view
    assert ui._view is None
    text = con.export_text()
    assert "steps" in text and "sync" in text and "hello from the log" in text


def test_log_pane_shows_the_newest_lines_on_a_short_terminal():
    v = ui.RunView(STEPS, tail=50)
    v.log("\n".join(f"line{i}" for i in range(40)))
    con = Console(width=40, height=12, record=True)
    con.print(v)
    text = con.export_text()
    assert "line39" in text and "line0\n" not in text


def test_mmss_and_stays_swapped():
    assert [ui.mmss(s) for s in (0, 5.9, 60, 125, 3725)] == [
        "0:00",
        "0:05",
        "1:00",
        "2:05",
        "62:05",
    ]
    assert ui.stays_swapped("minimega") == "minimega stays swapped"
    assert ui.stays_swapped("minimega and phenix") == "minimega and phenix stay swapped"


def rows(*verdicts):
    from burger.checks import Row

    return [Row("i", "c", v, "", []) for v in verdicts]


def test_summary_panel_box():
    p = ui.summary_panel("main", rows("ok", "ok", "FAIL"), "r.md", {"sync": 65, "up": 5}, False)
    assert (p.title, p.border_style) == ("main", "red")
    assert p.renderable.plain == (
        "2 ok   1 FAIL   \nsync 1:05 · up 0:05   total 1:10\nreport: r.md   experiment brought down"
    )
    p = ui.summary_panel("main", rows("ok", "WARN"), "r.md", left_up=True, swapped="phenix")
    assert p.border_style == "green"
    assert p.renderable.plain == (
        "1 ok   0 FAIL   1 WARN   \n"
        "report: r.md   experiment left up; phenix stays swapped until ./burger down main"
    )
    p = ui.summary_panel("main", rows("ok"), "r.md", left_up=True)  # nothing swapped to name
    assert p.renderable.plain.endswith("experiment left up")
    assert ui.summary_panel("main", [], "r.md").renderable.plain == "0 ok   0 FAIL   \nreport: r.md"


def test_results_table_styles_each_verdict():
    table = ui.results_table(rows("ok", "FAIL", "WARN", "advisory-FAIL", "skipped", "odd"))
    styles = [str(t.style) for t in table.columns[2].cells]
    assert styles == ["green", "red", "yellow", "yellow", "dim", ""]


def test_console_format_icons_by_level():
    class L:
        def __init__(self, name):
            self.name = name

    fmt = lambda name: ui._console_format({"level": L(name)})  # noqa: E731
    assert "<red>✗</red>" in fmt("ERROR") and "<red>✗</red>" in fmt("CRITICAL")
    assert "<green>✓</green>" in fmt("SUCCESS") and "<yellow>!</yellow>" in fmt("WARNING")
    assert "<dim>·</dim>" in fmt("DEBUG") and "<blue>•</blue>" in fmt("INFO")
    assert fmt("INFO").endswith(" {message}\n{exception}")


def test_spinner_in_each_display(monkeypatch):
    from contextlib import contextmanager

    seen = []
    with ui.spinner(lambda msg, *a: seen.append(("plain", msg, a))) as say:  # not a terminal
        say("waiting {}", 1)
    assert seen == [("plain", "waiting {}", (1,))]

    monkeypatch.setattr(ui, "_view", ui.RunView(STEPS))
    logged = []
    sink = ui.logger.add(lambda m: logged.append(m.record["message"]), level="INFO")
    with ui.spinner() as say:  # the two-pane view: the text goes to the log
        say("{} left", 3)
    ui.logger.remove(sink)
    assert logged == ["3 left"]
    monkeypatch.setattr(ui, "_view", None)

    class Status:
        def update(self, text):
            seen.append(("status", str(text)))

    @contextmanager
    def burger_status(console):
        seen.append(("console", console.stderr))
        yield Status()

    monkeypatch.setattr(ui, "burger_status", burger_status)
    monkeypatch.setattr(ui.sys.stderr, "isatty", lambda: True, raising=False)
    with ui.spinner() as say:  # a terminal: one live status line
        say("pass {}", 2)
    assert seen[-2:] == [("console", True), ("status", "pass 2")]


def test_burger_status_leads_with_the_spinning_burger():
    now = [0.0]
    status = ui.BurgerStatus(clock=lambda: now[0])
    status.update(ui.Text("waiting for VMs"))
    first = status.__rich__()
    now[0] = ui.spin.INTERVAL * 2.5
    later = status.__rich__()
    icons = [ui.spin.FRAMES[0], ui.spin.FRAMES[2]]
    assert [x.plain for x in (first, later)] == [
        "".join(ch for ch, _ in f) + " waiting for VMs" for f in icons
    ]


def test_burger_status_draws_the_burger_and_the_text_live():
    con = Console(force_terminal=True, width=60, record=True)
    with ui.burger_status(con) as status:
        status.update(ui.Text("pass 1"))
    text = con.export_text()
    assert "pass 1" in text and any(ch in text for ch in "▀▄")


def lines_of(renderable, width=60, height=24):
    con = Console(width=width, height=height, record=True)
    con.print(renderable)
    return con.export_text().splitlines()


def test_step_rows_are_adjacent_and_show_their_time():
    now = [0.0]
    v = ui.RunView(STEPS, clock=lambda: now[0])
    v.start("sync")
    now[0] = 65
    v.finish("sync")
    now[0] = 70
    v.start("build")
    now[0] = 100
    burger = ui.burger_icon(100).plain  # the running step's mark is the spinning burger
    shown = [(i, x.strip("│ ").split()) for i, x in enumerate(lines_of(v))]
    steps = [(i, w) for i, w in shown if w[:1] in (["✓"], [burger], ["·"])]
    assert [w for _, w in steps] == [["✓", "sync", "1:05"], [burger, "build", "0:30"], ["·", "up"]]
    assert [i for i, _ in steps] == [steps[0][0] + k for k in range(3)]  # no blank padding rows


def test_summary_panel_does_not_stretch_to_the_terminal():
    p = ui.summary_panel("main", rows("ok"), "r.md")
    assert max(len(x) for x in lines_of(p, width=80)) < 80


def test_running_mark_tumbles_with_the_clock():
    now = [0.0]
    v = ui.RunView(STEPS, clock=lambda: now[0])
    v.start("sync")
    marks = []
    for t in (0.0, ui.spin.INTERVAL * 1.5):
        now[0] = t
        marks.append(v._mark("running", now[0]).plain)
    assert marks[0] != marks[1]
    assert v._mark("ok", 0).plain == "✓"


def tty(width=80, height=60):
    return Console(force_terminal=True, width=width, height=height, record=True)


def test_banner_turns_once_then_stays(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    naps = []
    con = tty()
    ui.banner(con, sleep=naps.append)
    assert len(naps) == ui.SPIN_STEPS and sum(naps) == pytest.approx(ui.SPIN_SECS)
    text = con.export_text()
    assert "____" in text  # the figlet BURGER stays once the turn is over
    if ui.MASCOT is not None:
        assert ui.MASCOT.plain.split("\n")[0] in text


def test_banner_holds_still_off_a_live_terminal_or_when_it_does_not_fit(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    for con in (Console(force_terminal=False, record=True), tty(height=10), tty(width=20)):
        naps = []
        ui.banner(con, sleep=naps.append)
        assert naps == []
        assert "____" in con.export_text()


def test_banner_cells_keep_each_character_style():
    con = Console()
    cells = ui._cells(con, ui.Text("ab", style="bold red"))
    assert [ch for ch, _ in cells] == ["a", "b"]
    assert all(str(style) == "bold red" for _, style in cells)
    assert ui._assemble([("a", "red"), (" ", "")]).plain == "a"


def test_output_pane_appears_only_once_a_command_printed():
    v = ui.RunView(STEPS, tail=50)
    con = Console(width=40, height=20, record=True)
    con.print(v)
    assert "output" not in con.export_text()
    v.out("step 1/3 : FROM ubuntu\n")
    con.print(v)
    text = con.export_text()
    assert "output" in text and "step 1/3 : FROM ubuntu" in text


def test_panes_share_the_height_and_show_their_newest_lines():
    v = ui.RunView(STEPS, tail=50)
    v.log("\n".join(f"log{i}" for i in range(30)))
    for i in range(30):
        v.out(f"out{i}")
    con = Console(width=40, height=25, record=True)
    con.print(v)
    text = con.export_text()
    assert "log29" in text and "out29" in text
    assert "log21" not in text and "out21" not in text  # 8 lines each fit
    assert "log22" in text and "out22" in text
    assert len(text.splitlines()) <= 25


def test_output_goes_to_the_live_view_only(monkeypatch):
    monkeypatch.setattr(ui, "_view", None)
    assert not ui.is_live()
    ui.output("dropped")  # no view: nothing to write to, nothing raised
    v = ui.RunView(STEPS)
    monkeypatch.setattr(ui, "_view", v)
    assert ui.is_live()
    ui.output("kept\n")
    assert list(v.output) == ["kept"]


ALL = ("sync", "build", "install", "up", "scorch", "verify")


def box_rows(text):
    """The stack box's rows (top border to bottom border) and its left and right columns."""
    lines = text.splitlines()
    top = next(i for i, x in enumerate(lines) if "╭" in x and "╮" in x and i > len(ALL) + 2)
    x0, x1 = lines[top].rindex("╭"), lines[top].rindex("╮")
    bottom = next(i for i in range(top + 1, len(lines)) if "╰" in lines[i][x0 : x1 + 1])
    return lines[top : bottom + 1], x0, x1


def test_stack_box_sits_over_the_panes_on_a_big_terminal():
    v = ui.RunView(ALL, clock=lambda: 0.0)
    v.start("sync")
    text = "\n".join(lines_of(v, width=100, height=40))
    box, x0, x1 = box_rows(text)
    assert len(box) == ui.BOX_ROWS and x1 - x0 + 1 == ui.BOX_W
    assert "0 of 6 · sync" in box[-2]
    assert x1 < 100 - 1  # inside the pane, off its right border
    assert "steps" in text.splitlines()[0]  # the steps pane stays on top


def test_no_stack_box_when_the_terminal_is_small():
    v = ui.RunView(ALL, clock=lambda: 0.0)
    v.start("sync")
    for width, height in ((75, 40), (100, 22)):
        assert "of 6" not in "\n".join(lines_of(v, width=width, height=height))
    assert "of 6" in "\n".join(lines_of(v, width=76, height=23))  # the smallest that fits


def test_log_shows_through_the_clear_part_of_the_box():
    v = ui.RunView(ALL, clock=lambda: 0.0)
    v.log("\n".join("abcdefghij" * 9 for _ in range(40)))
    box, x0, x1 = box_rows("\n".join(lines_of(v, width=100, height=40)))
    inside = [row[x0 + 1 : x1] for row in box[1:-2]]
    assert all(set(r) <= set("abcdefghij ") for r in inside)  # nothing ran: all clear, log under it
    assert all("abc" in r for r in inside)


def test_see_through_cells_are_dimmed():
    v = ui.RunView(ALL, clock=lambda: 0.0)
    v.log("\n".join("abcdefghij" * 9 for _ in range(40)))
    con = Console(width=100, height=40)
    lines = con.render_lines(v, con.options)
    top = len(ALL) + 3
    x0 = 100 - ui.BOX_W - 2
    cut = list(Segment.divide(lines[top + 1], [x0 + 1, x0 + 2, 100]))[1]
    assert cut[0].style.dim and cut[0].text in "abcdefghij"


def test_the_stack_settles_before_the_view_stops():
    now = [0.0]
    v = ui.RunView(ALL, clock=lambda: now[0])
    for i, name in enumerate(ALL):
        now[0] = float(i)
        v.start(name)
        v.finish(name)
    top_row = lambda: ui.stack.frame(v.steps, v.stack_now())[0]  # noqa: E731
    assert any(top_row())  # the top bun has only just let go
    v.settle()
    assert not any(top_row())  # landed: the last frame on screen is the whole burger


def test_run_view_settles_on_the_way_out(monkeypatch):
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    with ui.run_view(tty(100, 40), ALL) as view:
        assert not view.settled
    assert view.settled


def test_stamp_keeps_the_line_width_over_wide_characters():
    line = [Segment("ab"), Segment("界界"), Segment("cd")]
    out = ui._stamp(line, 1, [("X", "red"), None, None])
    assert Segment.get_line_length(out) == Segment.get_line_length(line)
    assert "".join(s.text for s in out).startswith("aX")


def test_pane_borders_do_not_show_through_the_box():
    out = ui._stamp([Segment("╰──╯ab")], 0, [None] * 6)
    assert "".join(s.text for s in out) == "    ab"
