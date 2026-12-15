from burger import stack

ALL = ("sync", "build", "install", "up", "scorch", "verify")
BUN, PATTY = stack.COLOR["D"], stack.COLOR["P"]
KETCHUP, MUSTARD, LABEL = stack.COLOR["K"], stack.COLOR["M"], stack.COLOR["W"]


def steps(*states, names=ALL):
    """{name: RunView step} from (state, began, secs) per step; missing ones are pending."""
    out = {n: {"state": "pending", "began": 0.0, "secs": 0.0} for n in names}
    for n, (state, began, secs) in zip(names, states, strict=False):
        out[n] = {"state": state, "began": began, "secs": secs}
    return out


def colors(frame, rows=None):
    """Every color shown in `rows` of a frame (all rows by default)."""
    found = set()
    for r, row in enumerate(frame):
        if rows is None or r in rows:
            for cell in row:
                if cell:
                    found.update(x for x in cell[1].split(" on ") if x)
    return found


def test_frame_is_the_box_size_and_see_through_when_nothing_ran():
    frame = stack.frame(steps(), 0.0)
    assert len(frame) == stack.H // 2 and all(len(r) == stack.W for r in frame)
    assert colors(frame) == set()  # every cell None: the log shows through


def test_a_done_layer_rests_on_the_bottom():
    frame = stack.frame(steps(("ok", 0.0, 5.0)), 30.0)
    assert BUN in colors(frame, {len(frame) - 1})
    assert colors(frame, set(range(len(frame) - 1))) == set()


def test_the_running_layer_hovers_at_the_top_and_bobs():
    frames = [stack.frame(steps(("running", 0.0, 0.0)), t) for t in (0.0, stack.BOB * 1.5)]
    for f in frames:
        assert BUN in colors(f, {0}) and colors(f, {len(f) - 1}) == set()
    assert frames[0] != frames[1]


def test_a_finished_layer_falls_then_lands():
    s = steps(("ok", 0.0, 5.0))
    mid = stack.frame(s, 5.0 + stack.DROP * 0.7)
    rows = [r for r, row in enumerate(mid) if any(row)]
    assert 0 < rows[0] < len(mid) - 1  # in the air, not yet down
    assert stack.frame(s, 5.0) == stack.frame(steps(("running", 0.0, 0.0)), 0.0)


def test_layers_stack_in_burger_order_whatever_the_step_names():
    s = steps(("ok", 0, 1), ("ok", 1, 1), names=("sync", "build", "up", "lunch"))
    frame = stack.frame(s, 99.0)
    patty_rows = {r for r, row in enumerate(frame) for c in row if c and PATTY in c[1]}
    bun_rows = {r for r, row in enumerate(frame) for c in row if c and BUN in c[1]}
    assert max(patty_rows) <= min(bun_rows)  # patty on the bun, and no crash on 'lunch'


def sauce_run(t_after_patty):
    """Sync and build done, build finished at 10 s; the frame `t_after_patty` after it landed."""
    s = steps(("ok", 0.0, 4.0), ("ok", 4.0, 6.0), ("running", 10.0, 0.0))
    return stack.frame(s, 10.0 + stack.DROP + t_after_patty)


def test_bottles_come_in_only_to_sauce_the_patty():
    visit = stack.VISIT
    assert LABEL not in colors(sauce_run(-0.1))  # the patty is still falling
    assert LABEL in colors(sauce_run(stack.SAUCE_IN + 0.5))
    assert LABEL not in colors(sauce_run(visit + 0.1))


def test_bottles_stop_above_the_patty_and_spray_down():
    frame = sauce_run(stack.SAUCE_IN + 0.5)
    label = [r for r, row in enumerate(frame) for c in row if c and LABEL in c[1]]
    patty = [r for r, row in enumerate(frame) for c in row if c and PATTY in c[1]]
    assert max(label) < min(patty)


def test_sauce_spreads_and_stays_on_the_patty():
    assert {KETCHUP, MUSTARD} <= colors(sauce_run(99.0))
    early = colors(sauce_run(stack.SAUCE_IN + 0.05))
    assert LABEL in early


def test_no_sauce_before_build_finishes():
    s = steps(("ok", 0.0, 4.0), ("running", 4.0, 0.0))
    assert not {KETCHUP, MUSTARD} & colors(stack.frame(s, 20.0))


def test_a_failure_burns_the_whole_burger_and_smokes():
    s = steps(("ok", 0.0, 4.0), ("ok", 4.0, 6.0), ("FAIL", 10.0, 3.0))
    shown = colors(stack.frame(s, 60.0))
    assert not shown & {BUN, PATTY, KETCHUP, MUSTARD}  # nothing keeps its fresh color
    assert stack.BURNT["P"] in shown and stack.COLOR["F"] in shown  # char and smoke
    assert stack.COLOR["E"] in shown  # embers on the layer that failed


def test_a_failed_layer_lands_at_once():
    s = steps(("FAIL", 0.0, 3.0))
    frame = stack.frame(s, 3.0)
    assert stack.BURNT["D"] in colors(frame, {len(frame) - 1})


def test_status_line_says_where_the_run_is():
    assert stack.status(steps(), 0.0) == ("idle", "0 of 6")
    assert stack.status(steps(("ok", 0, 1), ("running", 1, 0)), 2.0) == (
        "running",
        "1 of 6 · build · grill",
    )
    s = steps(("ok", 0, 1), ("ok", 1, 1), ("running", 2, 0))
    assert stack.status(s, 2.0 + stack.DROP + 1.0) == ("running", "2 of 6 · install · sauce")
    assert stack.status(s, 60.0) == ("running", "2 of 6 · install")
    assert stack.status(steps(("ok", 0, 1), ("FAIL", 1, 1)), 9.0) == (
        "burnt",
        "burnt · build failed",
    )
    done = steps(*[("ok", i, 1) for i in range(6)])
    assert stack.status(done, 99.0) == ("done", "order up")


def test_burnt_icon_is_four_cells():
    assert len(stack.BURNT_ICON) == 4 and all(ch == "▀" for ch, _ in stack.BURNT_ICON)


# Exact pictures: one letter per pixel (stack.COLOR keys; b and c are char), "." is clear.
CHAR = {"#1c1c1c": "c", "#3a3a3a": "b"}
KEY = {v: k for k, v in stack.COLOR.items()} | CHAR
SAUCE = steps(("ok", 0.0, 4.0), ("ok", 4.0, 6.0), ("running", 10.0, 0.0))
BURNT = steps(("ok", 0, 4), ("ok", 4, 6), ("ok", 10, 5), ("ok", 15, 5), ("FAIL", 20, 3))


def picture(frame):
    rows = []
    for row in frame:
        top = bottom = ""
        for cell in row:
            ch, style = cell or (" ", "")
            halves = [KEY[x] for x in style.split(" on ") if x] + [".", "."]
            top += halves[0] if ch == "▀" else "."
            bottom += {"▀": halves[1], "▄": halves[0]}.get(ch, ".")
        rows += [top, bottom]
    return rows


def test_picture_hover():
    """a running layer hovers on the top pixel row."""
    assert picture(stack.frame(steps(("running", 0.0, 0.0)), 0.0)) == [
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
    ]


def test_picture_falling():
    """half way through its fall: a quarter of the way down."""
    assert picture(stack.frame(steps(("ok", 0.0, 5.0)), 5.25)) == [
        "..................",
        "..................",
        "..................",
        "..................",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
    ]


def test_picture_entering():
    """bottles half way in, in front of the hovering cheese."""
    assert picture(stack.frame(SAUCE, 10.75)) == [
        "..................",
        "YYYKKKKYYYYMMMMYYY",
        "...KKKK....MMMM...",
        "...KWWK....MWWM...",
        "...KKKK....MMMM...",
        "....KK......MM....",
        "....WW......WW....",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        ".PPPPPPPPPPPPPPPP.",
        "PPPHPPPPHPPPPHPPPP",
        ".PHPPPPHPPPPHPPPP.",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
    ]


def test_picture_stopped():
    """stopped two rows above the patty; mustard reached x=10 (W - 8)."""
    assert picture(stack.frame(SAUCE, 12.0)) == [
        "YYYYYYYYYYYYYYYYYY",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "...KKKK....MMMM...",
        "...KKKK....MMMM...",
        "...KWWK....MWWM...",
        "...KKKK....MMMM...",
        "....KK......MM....",
        "....WW......WW....",
        "....K.......M.....",
        "..................",
        ".PPKPPKPPPMPPMPPM.",
        "PPPHPPPPHPPPPHPPPP",
        ".PHPPPPHPPPPHPPPP.",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
    ]


def test_picture_reveal9():
    """ketchup has 9 columns: x=9 is not yet sauced."""
    assert picture(stack.frame(SAUCE, 12.125)) == [
        "YYYYYYYYYYYYYYYYYY",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "...KKKK....MMMM...",
        "...KKKK....MMMM...",
        "...KWWK....MWWM...",
        "...KKKK....MMMM...",
        "....KK......MM....",
        "....WW......WW....",
        "....K.......M.....",
        "..................",
        ".PPKPPKPPPMPPMPPM.",
        "PPPHPPPPHPPPPHPPPP",
        ".PHPPPPHPPPPHPPPP.",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
    ]


def test_picture_drip1():
    """the drop one pixel lower and to the right; ketchup reached x=9."""
    assert picture(stack.frame(SAUCE, 12.25)) == [
        "YYYYYYYYYYYYYYYYYY",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "...KKKK....MMMM...",
        "...KKKK....MMMM...",
        "...KWWK....MWWM...",
        "...KKKK....MMMM...",
        "....KK......MM....",
        "....WW......WW....",
        "..................",
        ".....K.......M....",
        ".PPKPPKPPKMPPMPPM.",
        "PPPHPPPPHPPPPHPPPP",
        ".PHPPPPHPPPPHPPPP.",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
    ]


def test_picture_leaving():
    """going back up; all the sauce is down."""
    assert picture(stack.frame(SAUCE, 13.5)) == [
        "..................",
        "YYYKKKKYYYYMMMMYYY",
        "...KKKK....MMMM...",
        "...KWWK....MWWM...",
        "...KKKK....MMMM...",
        "....KK......MM....",
        "....WW......WW....",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        ".MPKMPKMPKMPKMPKM.",
        "PPPHPPPPHPPPPHPPPP",
        ".PHPPPPHPPPPHPPPP.",
        ".DDDDDDDDDDDDDDDD.",
        "..DDDDDDDDDDDDDD..",
    ]


def test_picture_burnt():
    """char, embers on the failed tomato, three puffs of smoke."""
    assert picture(stack.frame(BURNT, 60.3)) == [
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "..................",
        "............F.....",
        "..................",
        ".........F........",
        "......F...........",
        "..................",
        ".cccEccc..ccccEcc.",
        "c.c.c.c.c.c.c.c.c.",
        "cccccccccccccccccc",
        "bbbbbbbbbbbbbbbbbb",
        ".cccccccccccccccc.",
        "cccccccccccccccccc",
        ".cccccccccccccccc.",
        ".bbbbbbbbbbbbbbbb.",
        "..bbbbbbbbbbbbbb..",
    ]


def test_status_says_sauce_only_while_the_bottles_visit():
    s = steps(("ok", 0, 1), ("ok", 1, 1), ("running", 2, 0))
    landed = 2.0 + stack.DROP

    def says_sauce(t):
        return stack.status(s, landed + t)[1].endswith(" · sauce")

    edges = [-0.25, 0.0, stack.VISIT - 0.25, stack.VISIT]
    assert [says_sauce(t) for t in edges] == [False, True, True, False]


def test_no_sauce_parts_show_while_the_patty_falls():
    for i in range(9):  # every 1/16 s from build done to the patty landing
        now = 10.0 + i * stack.DROP / 8
        assert not {KETCHUP, MUSTARD, LABEL} & colors(stack.frame(SAUCE, now)), now


def test_a_failure_during_the_sauce_sends_the_bottles_away():
    s = steps(("ok", 0.0, 4.0), ("ok", 4.0, 6.0), ("FAIL", 10.0, 1.0))
    assert LABEL not in colors(stack.frame(s, 10.0 + stack.DROP + 1.5))


def test_every_color_is_an_exact_256_color():
    # limactl shell and most ssh sessions get 256 colors; a near match turned the patty olive.
    from rich.color import Color, ColorSystem

    for c in [*stack.COLOR.values(), *stack.BURNT.values()]:
        assert Color.parse(c).downgrade(ColorSystem.EIGHT_BIT).get_truecolor().hex == c


# The grill: build runs from 3 s, after a sync of 3 s; the bun under it lands at 3.5 s.
GRILL, FLAME = stack.COLOR["I"], stack.COLOR["Q"]
MARKS = stack.COLOR["H"]


def grilling(secs=None):
    """Sync done, build running from 3 s (or done after `secs`)."""
    build = ("running", 3.0, 0.0) if secs is None else ("ok", 3.0, secs)
    return steps(("ok", 0.0, 3.0), build)


def test_picture_grill():
    """the patty hovers on the grate over tongues of flame in a dark kettle on its legs."""
    assert picture(stack.frame(grilling(), 5.0)) == GOLDEN_GRILL


def test_picture_grill_rising():
    """half way up from the bottom of the box, behind the bun."""
    assert picture(stack.frame(grilling(), 3.0 + stack.DROP + stack.RISE / 2)) == GOLDEN_IN


def test_picture_grill_sinking():
    """half way down and out while the seared patty drops in front of it."""
    assert picture(stack.frame(grilling(5.0), 8.0 + stack.DROP / 2)) == GOLDEN_OUT


def test_the_grill_waits_for_the_bun_and_leaves_as_the_patty_lands():
    assert GRILL not in colors(stack.frame(grilling(), 3.0 + stack.DROP))
    assert GRILL in colors(stack.frame(grilling(), 3.0 + stack.DROP + stack.RISE))
    assert GRILL in colors(stack.frame(grilling(5.0), 8.0))
    assert GRILL not in colors(stack.frame(grilling(5.0), 8.0 + stack.DROP))


def test_no_grill_when_build_fails_or_is_not_a_step():
    burnt = steps(("ok", 0.0, 3.0), ("FAIL", 3.0, 5.0))
    assert GRILL not in colors(stack.frame(burnt, 8.0))
    assert GRILL not in colors(stack.frame(steps(("running", 0.0, 0.0), names=("sync",)), 5.0))
    pending = steps(("running", 0.0, 0.0))
    assert GRILL not in colors(stack.frame(pending, 5.0))


def test_the_flames_flicker():
    a, b = (stack.frame(grilling(), t) for t in (5.0, 5.0 + stack.FLICKER))
    assert a != b and FLAME in colors(a) and FLAME in colors(b)


def flipping(t):
    return picture(stack.frame(grilling(), 3.0 + t))


def test_the_patty_flips_edge_on_then_shows_its_grill_marks():
    plain, edge = flipping(stack.FLIP - 0.25), flipping(stack.FLIP + 0.25)
    seared = flipping(stack.FLIP + stack.FLIPPING)
    assert "H" not in "".join(plain[:4]) and "H" in "".join(seared[:4])
    assert [r.count("P") for r in edge[:4]] == [0, 18, 0, 0]  # bob up: rows 0 to 2


def test_a_patty_grilled_past_a_flip_keeps_its_marks_and_chars_with_them():
    assert MARKS in colors(stack.frame(grilling(stack.FLIP), 60.0))
    assert MARKS not in colors(stack.frame(grilling(stack.FLIP - 0.5), 60.0))
    burnt = steps(("ok", 0.0, 3.0), ("FAIL", 3.0, stack.FLIP))
    assert stack.BURNT["H"] == stack.BURNT["P"]
    assert stack.BURNT["P"] in colors(stack.frame(burnt, 60.0))


GOLDEN_GRILL = [
    ".PPPPPPPPPPPPPPPP.",
    "PPPPPPPPPPPPPPPPPP",
    ".PPPPPPPPPPPPPPPP.",
    ".........Z.....Z..",
    "IIIIIIIIIIIIIIIIII",
    "NNNZNNNNEQZNNNEQZN",
    "NNZENNNZQQENNZQQEN",
    "NNEQZNNEQQQZNEQQQZ",
    "NZQQENZQQQQEZQQQQE",
    "NEQQQZEQQQQQEQQQQQ",
    "CEZEEZEEZEZEEZEEZC",
    ".CLLCCCCCCCCCCCCC.",
    "..CLCCCCCCCCCCCC..",
    "....CCCCCCCCCC....",
    "....C...CC...C....",
    "...C....CC....C...",
    "..................",
    "..................",
    ".DDDDDDDDDDDDDDDD.",
    "..DDDDDDDDDDDDDD..",
]


GOLDEN_IN = [
    "..................",
    ".PPPPPPPPPPPPPPPP.",
    "PPPPPPPPPPPPPPPPPP",
    ".PPPPPPPPPPPPPPPP.",
    "..................",
    "..................",
    "..................",
    "..................",
    "..................",
    "..................",
    "..................",
    "..Z.....Z.........",
    "IIIIIIIIIIIIIIIIII",
    "NEQZNNNEQZNNNNNNNN",
    "ZQQENNZQQENNNNZNNN",
    "EQQQZNEQQQZNNZENNN",
    "QQQQEZQQQQENNEQZNN",
    "QQQQQEQQQQQNZQQENZ",
    "CDDDDDDDDDDDDDDDDC",
    ".CDDDDDDDDDDDDDDC.",
]


GOLDEN_OUT = [
    "..................",
    "..................",
    "..................",
    "..................",
    ".PPPPPPPPPPPPPPPP.",
    "PPPHPPPPHPPPPHPPPP",
    ".PHPPPPHPPPPHPPPP.",
    "..................",
    "..................",
    "..................",
    "..................",
    "..Z.....Z.........",
    "IIIIIIIIIIIIIIIIII",
    "NEQZNNNEQZNNNNNNNN",
    "ZQQENNZQQENNNNZNNN",
    "EQQQZNEQQQZNNZENNN",
    "QQQQEZQQQQENNEQZNN",
    "QQQQQEQQQQQNZQQENZ",
    "CDDDDDDDDDDDDDDDDC",
    ".CDDDDDDDDDDDDDDC.",
]
