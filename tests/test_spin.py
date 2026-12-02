import math

from burger import spin


def plain(rows):
    return ["".join(ch for ch, _ in row) for row in rows]


def test_each_tumble_frame_is_four_cells_with_no_gaps():
    assert len(spin.FRAMES) == 4
    for frame in spin.FRAMES:
        assert len(frame) == 4
        assert all(ch in "▀▄" for ch, _ in frame)  # every cell shows part of the burger


def test_upright_burger_is_a_bun_dome_over_patty_and_lettuce():
    assert spin.FRAMES[0] == [
        ("▄", "#5fae3c"),  # lettuce peeks out under an empty corner
        ("▀", "#d9a25f on #6b3a1f"),  # bun over patty
        ("▀", "#d9a25f on #6b3a1f"),
        ("▄", "#5fae3c"),
    ]


def test_cell_halves():
    assert spin._cell(".", ".") == (" ", "")
    assert spin._cell("B", ".") == ("▀", "#d9a25f")


def test_icon_steps_one_frame_per_interval_and_wraps():
    step = spin.INTERVAL
    assert [spin.icon(step * i + step / 2) for i in range(5)] == [*spin.FRAMES, spin.FRAMES[0]]


def art(*lines):
    return [[(ch, "s") for ch in line] for line in lines]


def test_face_on_turn_is_the_art_padded_to_the_block_width():
    out = spin.turn(art("ab", "abcd"), 0.0)
    assert plain(out) == ["ab  ", "abcd"]
    assert out[1][0] == ("a", "s")


def test_half_turn_shows_the_back_mirrored():
    assert plain(spin.turn(art("/ab(", "<cd]"), math.pi)) == [")ba\\", "[dc>"]


def test_edge_on_shows_nothing_and_a_steep_angle_squeezes_to_the_axis():
    assert plain(spin.turn(art("abcde"), math.pi / 2)) == ["     "]
    squeezed = plain(spin.turn(art("abcde"), math.acos(0.5)))[0]
    assert squeezed[2] == "c" and squeezed[0] == squeezed[4] == " "  # squeezed toward the middle


def test_turn_of_nothing():
    assert spin.turn([], 1.0) == []


def test_one_full_turn_ends_face_on():
    turn = spin.angles(24)
    assert len(turn) == 24 and math.isclose(turn[-1], 2 * math.pi)
    assert plain(spin.turn(art("abc"), turn[-1])) == ["abc"]
