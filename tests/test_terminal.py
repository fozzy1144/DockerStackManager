"""The terminal emulator's screen and key encoding.

Pure: a :class:`core.terminal.Screen` is fed the bytes a shell would send and
its grid is read back. No window, no SSH.
"""

import unittest

from core.terminal import (
    PLAIN,
    Screen,
    Style,
    encode_key,
    encode_paste,
    palette_color,
    style_runs,
)

ESC = "\x1b"


def _screen(text: str = "", cols: int = 20, rows: int = 5, **kwargs) -> Screen:
    screen = Screen(cols, rows, **kwargs)
    screen.feed(text)
    return screen


def _style_at(screen: Screen, x: int, y: int) -> Style:
    return screen.lines[y][x][1]


class TestText(unittest.TestCase):
    def test_plain_text_and_newlines(self):
        screen = _screen("hello\r\nworld")
        self.assertEqual(screen.display()[:2], ["hello", "world"])
        self.assertEqual((screen.x, screen.y), (5, 1))

    def test_a_bare_linefeed_keeps_the_column(self):
        self.assertEqual(_screen("ab\ncd").display()[:2], ["ab", "  cd"])

    def test_carriage_return_overprints(self):
        self.assertEqual(_screen("12345\rab").row_text(0), "ab345")

    def test_backspace_and_tab(self):
        self.assertEqual(_screen("abc\b\bX").row_text(0), "aXc")
        self.assertEqual(_screen("a\tb").row_text(0), "a       b")

    def test_long_lines_wrap(self):
        screen = _screen("abcdefgh", cols=5)
        self.assertEqual(screen.display()[:2], ["abcde", "fgh"])

    def test_the_wrap_waits_for_the_next_character(self):
        # A full row followed by a newline must not leave a blank row between.
        screen = _screen("abcde\r\nx", cols=5)
        self.assertEqual(screen.display()[:2], ["abcde", "x"])

    def test_no_wrap_when_autowrap_is_off(self):
        screen = _screen(f"{ESC}[?7labcdefgh", cols=5)
        self.assertEqual(screen.display()[:2], ["abcdh", ""])

    def test_output_past_the_last_row_scrolls_into_history(self):
        screen = _screen("1\r\n2\r\n3\r\n4", rows=3)
        self.assertEqual(screen.display(), ["2", "3", "4"])
        self.assertEqual(["".join(c for c, _ in line).rstrip() for line in screen.history], ["1"])
        self.assertEqual(screen.history_total, 1)

    def test_history_is_bounded(self):
        screen = _screen("".join(f"{n}\r\n" for n in range(50)), rows=2, history=10)
        self.assertEqual(len(screen.history), 10)
        self.assertEqual(screen.history_total, 49)

    def test_wide_and_combining_characters(self):
        screen = _screen("a漢b")
        self.assertEqual([char for char, _ in screen.lines[0][:4]], ["a", "漢", "", "b"])
        screen = _screen("e\u0301x")
        self.assertEqual([char for char, _ in screen.lines[0][:2]], ["e\u0301", "x"])

    def test_line_drawing_characters(self):
        screen = _screen(f"{ESC}(0lqk{ESC}(Blqk")
        self.assertEqual(screen.row_text(0), "┌─┐lqk")

    def test_input_may_stop_mid_sequence(self):
        screen = Screen(20, 3)
        for piece in ("ab", ESC, "[", "3", "1mc", f"{ESC}]0;ti", f"tle{ESC}", "\\d"):
            screen.feed(piece)
        self.assertEqual(screen.row_text(0), "abcd")
        self.assertEqual(_style_at(screen, 2, 0).fg, 1)
        self.assertEqual(screen.title, "title")


class TestCursor(unittest.TestCase):
    def test_absolute_and_relative_moves(self):
        screen = _screen(f"{ESC}[3;5HX{ESC}[2A{ESC}[3DY{ESC}[BZ{ESC}[10GW")
        self.assertEqual(screen.display()[:3], ["  Y", "   Z     W", "    X"])

    def test_moves_stop_at_the_edges(self):
        screen = _screen(f"{ESC}[99;99H{ESC}[99B{ESC}[99C")
        self.assertEqual((screen.x, screen.y), (19, 4))
        screen.feed(f"{ESC}[99A{ESC}[99D")
        self.assertEqual((screen.x, screen.y), (0, 0))

    def test_save_and_restore(self):
        screen = _screen(f"ab{ESC}7{ESC}[4;4H{ESC}[31mX{ESC}8c")
        self.assertEqual(screen.row_text(0), "abc")
        self.assertEqual(_style_at(screen, 2, 0), PLAIN)

    def test_cursor_position_report(self):
        screen = _screen(f"{ESC}[2;7H{ESC}[6n{ESC}[5n{ESC}[c")
        self.assertEqual(screen.responses, [f"{ESC}[2;7R", f"{ESC}[0n", f"{ESC}[?1;2c"])

    def test_visibility_and_key_modes(self):
        screen = _screen(f"{ESC}[?25l{ESC}[?1h{ESC}[?2004h")
        self.assertFalse(screen.cursor_visible)
        self.assertTrue(screen.application_cursor)
        self.assertTrue(screen.bracketed_paste)
        screen.feed(f"{ESC}[?25h{ESC}[?1l{ESC}[?2004l")
        self.assertTrue(screen.cursor_visible)
        self.assertFalse(screen.application_cursor or screen.bracketed_paste)


class TestErasing(unittest.TestCase):
    def test_erase_in_line(self):
        self.assertEqual(_screen(f"abcdef{ESC}[3D{ESC}[K").row_text(0), "abc")
        self.assertEqual(_screen(f"abcdef{ESC}[3D{ESC}[1K").row_text(0), "    ef")
        self.assertEqual(_screen(f"abcdef{ESC}[2K").row_text(0), "")

    def test_erase_in_display(self):
        screen = _screen(f"aa\r\nbb\r\ncc{ESC}[2;2H{ESC}[J")
        self.assertEqual(screen.display()[:3], ["aa", "b", ""])
        screen = _screen(f"aa\r\nbb\r\ncc{ESC}[2;2H{ESC}[1J")
        self.assertEqual(screen.display()[:3], ["", "", "cc"])
        screen = _screen(f"aa\r\nbb{ESC}[2J")
        self.assertEqual(screen.display(), [""] * 5)

    def test_clearing_the_scrollback(self):
        screen = _screen("1\r\n2\r\n3", rows=2)
        screen.feed(f"{ESC}[3J")
        self.assertEqual(len(screen.history), 0)
        self.assertTrue(screen.history_cleared)

    def test_erased_cells_take_the_current_background(self):
        screen = _screen(f"{ESC}[44m{ESC}[K")
        self.assertEqual(_style_at(screen, 10, 0), Style(bg=4))

    def test_insert_delete_and_erase_characters(self):
        self.assertEqual(_screen(f"abcdef{ESC}[1;2H{ESC}[2P").row_text(0), "adef")
        self.assertEqual(_screen(f"abcdef{ESC}[1;2H{ESC}[2@").row_text(0), "a  bcdef")
        self.assertEqual(_screen(f"abcdef{ESC}[1;2H{ESC}[2X").row_text(0), "a  def")

    def test_insert_mode(self):
        self.assertEqual(_screen(f"abc{ESC}[1;2H{ESC}[4hXY{ESC}[4lZ").row_text(0), "aXYZc")

    def test_repeat(self):
        self.assertEqual(_screen(f"a-{ESC}[3b").row_text(0), "a----")


class TestScrolling(unittest.TestCase):
    def test_a_scroll_region_leaves_the_rest_alone(self):
        screen = _screen(f"1\r\n2\r\n3\r\n4\r\n5{ESC}[2;4r{ESC}[4;1H\nX")
        self.assertEqual(screen.display(), ["1", "3", "4", "X", "5"])
        self.assertEqual(len(screen.history), 0)  # Only the top of the screen is history.

    def test_reverse_index_scrolls_down(self):
        screen = _screen(f"1\r\n2\r\n3{ESC}[H{ESC}MX")
        self.assertEqual(screen.display()[:4], ["X", "1", "2", "3"])

    def test_insert_and_delete_lines(self):
        screen = _screen(f"1\r\n2\r\n3{ESC}[2;1H{ESC}[L")
        self.assertEqual(screen.display()[:4], ["1", "", "2", "3"])
        screen = _screen(f"1\r\n2\r\n3{ESC}[1;1H{ESC}[M")
        self.assertEqual(screen.display()[:3], ["2", "3", ""])
        self.assertEqual(len(screen.history), 0)

    def test_scroll_up_and_down(self):
        self.assertEqual(_screen(f"1\r\n2\r\n3{ESC}[S").display()[:3], ["2", "3", ""])
        self.assertEqual(_screen(f"1\r\n2{ESC}[2T").display()[:4], ["", "", "1", "2"])

    def test_changed_rows_are_reported(self):
        screen = _screen("x", rows=4)
        screen.dirty.clear()
        screen.feed(f"{ESC}[3;1Hy")
        self.assertEqual(screen.dirty, {2})
        screen.dirty.clear()
        screen.feed("\r\n\r\n")
        self.assertEqual(screen.dirty, {0, 1, 2, 3})


class TestAlternateScreen(unittest.TestCase):
    def test_full_screen_programs_leave_the_shell_untouched(self):
        screen = _screen(f"prompt$ {ESC}[?1049h{ESC}[2Jeditor\r\n\r\n\r\n\r\n\r\n\r\n")
        self.assertTrue(screen.alternate)
        self.assertEqual(len(screen.history), 0)  # Nothing in there is history.
        screen.feed(f"{ESC}[?1049l")
        self.assertFalse(screen.alternate)
        self.assertEqual(screen.row_text(0), "prompt$")
        self.assertEqual((screen.x, screen.y), (8, 0))

    def test_each_visit_starts_blank(self):
        screen = _screen(f"{ESC}[?1049hjunk{ESC}[?1049l{ESC}[?1049h")
        self.assertEqual(screen.display(), [""] * 5)


class TestColour(unittest.TestCase):
    def test_basic_bright_and_reset(self):
        screen = _screen(f"{ESC}[1;31;42mA{ESC}[91;104mB{ESC}[39;49mC{ESC}[0mD")
        self.assertEqual(_style_at(screen, 0, 0), Style(fg=1, bg=2, bold=True))
        self.assertEqual(_style_at(screen, 1, 0), Style(fg=9, bg=12, bold=True))
        self.assertEqual(_style_at(screen, 2, 0), Style(bold=True))
        self.assertEqual(_style_at(screen, 3, 0), PLAIN)

    def test_256_and_true_colour(self):
        screen = _screen(f"{ESC}[38;5;208mA{ESC}[48;2;1;2;3mB{ESC}[38:2::10:20:30mC{ESC}[38:5:99mD")
        self.assertEqual(_style_at(screen, 0, 0).fg, 208)
        self.assertEqual(_style_at(screen, 1, 0).bg, "#010203")
        self.assertEqual(_style_at(screen, 2, 0).fg, "#0a141e")
        self.assertEqual(_style_at(screen, 3, 0).fg, 99)

    def test_a_colour_does_not_swallow_what_follows_it(self):
        screen = _screen(f"{ESC}[38;5;10;1mA")
        self.assertEqual(_style_at(screen, 0, 0), Style(fg=10, bold=True))

    def test_attributes(self):
        screen = _screen(f"{ESC}[2;3;4;7mA{ESC}[22;23;24;27mB")
        self.assertEqual(_style_at(screen, 0, 0),
                         Style(dim=True, italic=True, underline=True, reverse=True))
        self.assertEqual(_style_at(screen, 1, 0), PLAIN)

    def test_the_palette(self):
        base = tuple(f"#{n:06x}" for n in range(16))
        self.assertEqual(palette_color(3, base), "#000003")
        self.assertEqual(palette_color(16, base), "#000000")
        self.assertEqual(palette_color(196, base), "#ff0000")
        self.assertEqual(palette_color(231, base), "#ffffff")
        self.assertEqual(palette_color(232, base), "#080808")
        self.assertEqual(palette_color(255, base), "#eeeeee")

    def test_runs_merge_cells_and_drop_trailing_blanks(self):
        screen = _screen(f"ab{ESC}[31mcd{ESC}[0m  ")
        self.assertEqual(style_runs(screen.lines[0]), [("ab", PLAIN), ("cd", Style(fg=1))])
        self.assertEqual(style_runs(screen.lines[0], keep=6),
                         [("ab", PLAIN), ("cd", Style(fg=1)), ("  ", PLAIN)])
        self.assertEqual(style_runs(screen.lines[1]), [])


class TestOtherSequences(unittest.TestCase):
    def test_titles_and_ignored_strings(self):
        screen = _screen(f"{ESC}]0;user@host: ~\x07a{ESC}]8;;http://x{ESC}\\b{ESC}Pjunk{ESC}\\c")
        self.assertEqual(screen.title, "user@host: ~")
        self.assertEqual(screen.row_text(0), "abc")

    def test_unknown_sequences_are_swallowed_whole(self):
        self.assertEqual(_screen(f"a{ESC}[?1000h{ESC}[>4;2m{ESC}[2 q{ESC}=b{ESC}[22;0;0tc").row_text(0),
                         "abc")

    def test_bell(self):
        self.assertTrue(_screen("\x07").bell)

    def test_full_reset(self):
        screen = _screen(f"{ESC}[31mjunk{ESC}[?1049h{ESC}c")
        self.assertEqual(screen.display(), [""] * 5)
        self.assertFalse(screen.alternate)
        self.assertEqual(screen.style, PLAIN)


class TestResize(unittest.TestCase):
    def test_growing_adds_blank_space(self):
        screen = _screen("ab\r\ncd", cols=4, rows=2)
        screen.resize(8, 4)
        self.assertEqual(screen.display(), ["ab", "cd", "", ""])
        self.assertEqual((screen.cols, screen.rows, len(screen.lines[0])), (8, 4, 8))
        self.assertEqual(screen.dirty, {0, 1, 2, 3})

    def test_shrinking_drops_blank_rows_below_the_cursor_first(self):
        screen = _screen("ab\r\ncd", rows=5)
        screen.resize(20, 3)
        self.assertEqual(screen.display(), ["ab", "cd", ""])
        self.assertEqual(len(screen.history), 0)

    def test_shrinking_further_scrolls_the_top_into_history(self):
        screen = _screen("1\r\n2\r\n3\r\n4", rows=4)
        screen.resize(20, 2)
        self.assertEqual(screen.display(), ["3", "4"])
        self.assertEqual((len(screen.history), screen.y), (2, 1))

    def test_narrowing_cuts_lines_and_keeps_the_cursor_inside(self):
        screen = _screen("abcdefgh", cols=10)
        screen.resize(4, 5)
        self.assertEqual(screen.row_text(0), "abcd")
        self.assertEqual(screen.x, 3)
        screen.feed("\r\nok")
        self.assertEqual(screen.row_text(1), "ok")

    def test_resizing_inside_a_full_screen_program(self):
        screen = _screen(f"shell{ESC}[?1049hvim", rows=4)
        screen.resize(20, 2)
        screen.feed(f"{ESC}[?1049l")
        self.assertEqual(len(screen.lines), 2)
        self.assertIn("shell", ["".join(c for c, _ in line).rstrip()
                                for line in list(screen.history) + screen.lines])


class TestKeys(unittest.TestCase):
    def test_typing(self):
        self.assertEqual(encode_key("a", "a"), "a")
        self.assertEqual(encode_key("A", "A", shift=True), "A")
        self.assertEqual(encode_key("eacute", "é"), "é")
        self.assertEqual(encode_key("Return", "\r"), "\r")
        self.assertEqual(encode_key("BackSpace", "\x08"), "\x7f")
        self.assertEqual(encode_key("Tab", "\t"), "\t")
        self.assertEqual(encode_key("Escape", "\x1b"), ESC)

    def test_modifier_keys_alone_send_nothing(self):
        for keysym in ("Shift_L", "Control_R", "Alt_L", "Caps_Lock", "Win_L"):
            self.assertEqual(encode_key(keysym, ""), "")

    def test_control_combinations(self):
        self.assertEqual(encode_key("c", "\x03", ctrl=True), "\x03")
        self.assertEqual(encode_key("d", "", ctrl=True), "\x04")
        self.assertEqual(encode_key("Z", "", ctrl=True, shift=True), "\x1a")
        self.assertEqual(encode_key("space", " ", ctrl=True), "\x00")
        self.assertEqual(encode_key("bracketleft", "", ctrl=True), ESC)
        self.assertEqual(encode_key("BackSpace", "", ctrl=True), "\x08")

    def test_alt_prefixes_escape(self):
        self.assertEqual(encode_key("b", "b", alt=True), f"{ESC}b")
        self.assertEqual(encode_key("BackSpace", "", alt=True), f"{ESC}\x7f")

    def test_altgr_types_its_character(self):
        self.assertEqual(encode_key("at", "@", ctrl=True, alt=True), "@")

    def test_cursor_keys(self):
        self.assertEqual(encode_key("Up"), f"{ESC}[A")
        self.assertEqual(encode_key("Up", application_cursor=True), f"{ESC}OA")
        self.assertEqual(encode_key("Left", ctrl=True), f"{ESC}[1;5D")
        self.assertEqual(encode_key("Right", shift=True, alt=True), f"{ESC}[1;4C")
        self.assertEqual(encode_key("Home"), f"{ESC}[H")
        self.assertEqual(encode_key("End", application_cursor=True), f"{ESC}OF")

    def test_editing_and_function_keys(self):
        self.assertEqual(encode_key("Delete"), f"{ESC}[3~")
        self.assertEqual(encode_key("Prior"), f"{ESC}[5~")
        self.assertEqual(encode_key("Next", shift=True), f"{ESC}[6;2~")
        self.assertEqual(encode_key("F1"), f"{ESC}OP")
        self.assertEqual(encode_key("F5"), f"{ESC}[15~")
        self.assertEqual(encode_key("F12", ctrl=True), f"{ESC}[24;5~")
        self.assertEqual(encode_key("F2", shift=True), f"{ESC}[1;2Q")
        self.assertEqual(encode_key("Tab", "\t", shift=True), f"{ESC}[Z")
        self.assertEqual(encode_key("ISO_Left_Tab"), f"{ESC}[Z")

    def test_paste(self):
        self.assertEqual(encode_paste("a\r\nb\nc", False), "a\rb\rc")
        self.assertEqual(encode_paste("ls\n", True), f"{ESC}[200~ls\r{ESC}[201~")
        # A pasted escape must not be able to close the bracket early.
        self.assertEqual(encode_paste(f"x{ESC}[201~rm", True), f"{ESC}[200~x[201~rm{ESC}[201~")


if __name__ == "__main__":
    unittest.main()
