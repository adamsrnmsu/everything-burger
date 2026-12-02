import pytest
from rich.console import Console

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
