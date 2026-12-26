"""A terminal emulator's screen: bytes from a remote shell in, a grid of styled cells out.

An interactive shell does not send lines of text; it sends a stream of text
mixed with control sequences that move a cursor around a grid, recolour it,
scroll parts of it and switch to a second screen for full-screen programs.
:class:`Screen` interprets that stream the way xterm does — enough of it that a
prompt with colours, ``htop``, ``vim``, ``nano``, ``less`` and ``docker`` progress
bars draw correctly — and says which rows changed, so a widget can repaint only
those.

Nothing here knows about Tk or SSH, which is what lets it be tested by feeding
it strings. :func:`encode_key` is the other direction: a key press to the bytes
a terminal sends for it.
"""

import re
import unicodedata
from collections import deque
from dataclasses import dataclass, replace
from typing import Optional, Union

Color = Union[int, str, None]
"""A palette index (0–255), an ``#rrggbb`` string, or ``None`` for the default."""


@dataclass(frozen=True, slots=True)
class Style:
    fg: Color = None
    bg: Color = None
    bold: bool = False
    dim: bool = False
    italic: bool = False
    underline: bool = False
    reverse: bool = False


PLAIN = Style()
Cell = tuple[str, Style]
"""One grid position: its text and style. The text is ``""`` for the second
half of a double-width character, and may carry combining marks."""

_GROUND, _ESC, _CSI, _OSC, _STRING, _CHARSET, _SKIP = range(7)

# Text the ground state can print without looking at each character.
_PRINTABLE = re.compile(r"[^\x00-\x1f\x7f-\x9f]+")

# DEC special graphics: what ``ESC ( 0`` turns these letters into. Curses draws
# its boxes with them whatever the locale says.
_LINE_DRAWING = dict(zip(
    "`afgjklmnopqrstuvwxyz{|}~",
    "◆▒°±┘┐┌└┼⎺⎻─⎼⎽├┤┴┬│≤≥π≠£·",
))

_MAX_STRING = 4096
"""Longest OSC payload kept; anything longer is someone's mistake or mischief."""


def _char_width(char: str) -> int:
    """Columns a character occupies: 0 for a combining mark, 2 for wide CJK."""
    if char < "\u0300":
        return 1
    if unicodedata.combining(char) or unicodedata.category(char) in ("Mn", "Me", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


class Screen:
    """The grid a terminal shows, driven by :meth:`feed`.

    ``lines`` is the visible grid, top row first. Rows that scroll off the top
    of the main screen go to ``history``; ``history_total`` counts every row
    ever sent there, so a view can tell how many are new since it last looked.
    ``dirty`` holds the indexes of rows that changed; the view clears it.
    ``responses`` collects replies the terminal owes the remote end (a program
    asking where the cursor is, say), to be written back to it.
    """

    def __init__(self, cols: int = 80, rows: int = 24, history: int = 5000):
        self.cols = max(2, cols)
        self.rows = max(1, rows)
        self.history: deque[list[Cell]] = deque(maxlen=history)
        self.history_total = 0
        self.history_cleared = False
        self.dirty: set[int] = set()
        self.responses: list[str] = []
        self.title = ""
        self.bell = False
        self._state = _GROUND
        self._reset()

    # ── State ───────────────────────────────────────────────────────────────

    def _reset(self) -> None:
        self._main = [self._blank_line() for _ in range(self.rows)]
        self._alt = [self._blank_line() for _ in range(self.rows)]
        self.lines = self._main
        self.alternate = False
        self.x = self.y = 0
        self.style = PLAIN
        self.top, self.bottom = 0, self.rows - 1
        self.cursor_visible = True
        self.application_cursor = False
        self.bracketed_paste = False
        self._autowrap = True
        self._origin = False
        self._insert = False
        self._wrap_pending = False
        self._graphics = [False, False]  # Whether G0 and G1 are line drawing.
        self._shift = 0
        self._charset_slot = 0
        self._saved: dict[bool, tuple] = {}
        self._last_char = ""
        self._params = ""
        self._intermediate = ""
        self._string = ""
        self._string_escape = False
        self._state = _GROUND
        self.dirty = set(range(self.rows))

    def _blank(self) -> Cell:
        """An erased cell: blank, in the current background (as xterm does)."""
        return (" ", Style(bg=self.style.bg) if self.style.bg is not None else PLAIN)

    def _blank_line(self, cell: Cell = (" ", PLAIN)) -> list[Cell]:
        return [cell] * self.cols

    def row_text(self, row: int) -> str:
        """The text of one visible row, without trailing blanks."""
        return "".join(char for char, _style in self.lines[row]).rstrip()

    def display(self) -> list[str]:
        """The visible text, one string per row. For tests and debugging."""
        return [self.row_text(row) for row in range(self.rows)]

    # ── Input ───────────────────────────────────────────────────────────────

    def feed(self, text: str) -> None:
        """Interpret ``text`` from the remote end. May stop mid-sequence."""
        position, length = 0, len(text)
        while position < length:
            if self._state == _GROUND:
                run = _PRINTABLE.match(text, position)
                if run is not None:
                    self._print(run.group())
                    position = run.end()
                    continue
            self._step(text[position])
            position += 1

    def _step(self, char: str) -> None:
        state = self._state
        if state == _GROUND:
            if char == "\x1b":
                self._state = _ESC
            else:
                self._control(char)
        elif state == _ESC:
            self._escape(char)
        elif state == _CSI:
            if "0" <= char <= "?":
                self._params += char
            elif " " <= char <= "/":
                self._intermediate += char
            elif "@" <= char <= "~":
                self._state = _GROUND
                self._csi(char)
            elif char == "\x1b":
                self._state = _ESC
            else:
                self._control(char)  # Controls act even mid-sequence.
        elif state in (_OSC, _STRING):
            if self._string_escape:
                self._string_escape = False
                self._end_string()
                if char != "\\":  # Not the ST we assumed: it starts a new sequence.
                    self._escape(char)
            elif char == "\x1b":
                self._string_escape = True
            elif char == "\x07":
                self._end_string()
            elif state == _OSC and len(self._string) < _MAX_STRING:
                self._string += char
        elif state == _CHARSET:
            self._graphics[self._charset_slot] = char == "0"
            self._state = _GROUND
        else:  # _SKIP: one byte of a sequence that means nothing to us.
            self._state = _GROUND

    def _control(self, char: str) -> None:
        if char == "\n" or char == "\x0b" or char == "\x0c":
            self._wrap_pending = False
            self._index()
        elif char == "\r":
            self._wrap_pending = False
            self.x = 0
        elif char == "\b":
            self._wrap_pending = False
            self.x = max(0, self.x - 1)
        elif char == "\t":
            self.x = min(self.cols - 1, (self.x // 8 + 1) * 8)
        elif char == "\x07":
            self.bell = True
        elif char == "\x0e":
            self._shift = 1
        elif char == "\x0f":
            self._shift = 0

    def _escape(self, char: str) -> None:
        self._state = _GROUND
        if char == "[":
            self._params = self._intermediate = ""
            self._state = _CSI
        elif char == "]":
            self._string, self._string_escape, self._state = "", False, _OSC
        elif char in "PX^_":  # DCS, SOS, PM, APC: strings we skip to the end of.
            self._string, self._string_escape, self._state = "", False, _STRING
        elif char in "()":
            self._charset_slot = "()".index(char)
            self._state = _CHARSET
        elif char in "*+#%":
            self._state = _SKIP
        elif char == "7":
            self._save_cursor()
        elif char == "8":
            self._restore_cursor()
        elif char == "D":
            self._index()
        elif char == "E":
            self.x = 0
            self._index()
        elif char == "M":
            self._reverse_index()
        elif char == "c":
            self._reset()
        elif char == "\x1b":
            self._state = _ESC

    def _end_string(self) -> None:
        if self._state == _OSC:
            code, _, value = self._string.partition(";")
            if code in ("0", "2"):
                self.title = value
        self._string = ""
        self._state = _GROUND

    # ── Printing ────────────────────────────────────────────────────────────

    def _print(self, text: str) -> None:
        if self._graphics[self._shift]:
            text = "".join(_LINE_DRAWING.get(char, char) for char in text)
        self._last_char = text[-1]
        if text.isascii():
            self._print_narrow(text)
            return
        for char in text:
            width = _char_width(char)
            if width == 1:
                self._print_narrow(char)
            elif width == 0:
                self._combine(char)
            else:
                if self.x >= self.cols - 1 and not self._wrap_pending and self._autowrap:
                    self._wrap_pending = True  # No room for both halves here.
                self._print_narrow(char)
                if not self._wrap_pending:
                    self._print_narrow("\0")

    def _print_narrow(self, text: str) -> None:
        """Write characters that each take one cell (``\\0`` marks a wide tail)."""
        style, cols = self.style, self.cols
        while text:
            if self._wrap_pending:
                self._wrap_pending = False
                self.x = 0
                self._index()
            room = cols - self.x
            piece, text = text[:room], text[room:]
            cells = [("" if char == "\0" else char, style) for char in piece]
            line = self.lines[self.y]
            if self._insert:
                line[self.x:self.x] = cells
                del line[cols:]
            else:
                line[self.x:self.x + len(cells)] = cells
            self.dirty.add(self.y)
            self.x += len(cells)
            if self.x >= cols:
                self.x = cols - 1
                if not self._autowrap:
                    if text:  # The rest overprints the last column, one by one.
                        line[cols - 1] = (text[-1], style)
                    return
                self._wrap_pending = True

    def _combine(self, mark: str) -> None:
        """Attach a combining mark to the character before the cursor."""
        x = self.x if self._wrap_pending else self.x - 1
        if x < 0:
            return
        line = self.lines[self.y]
        char, style = line[x]
        line[x] = (char + mark, style)
        self.dirty.add(self.y)

    # ── Movement and scrolling ──────────────────────────────────────────────

    def _index(self) -> None:
        """Move down a row, scrolling the region if already on its last."""
        if self.y == self.bottom:
            self._scroll_up(1)
        elif self.y < self.rows - 1:
            self.y += 1

    def _reverse_index(self) -> None:
        if self.y == self.top:
            self._scroll_down(1)
        elif self.y > 0:
            self.y -= 1

    def _scroll_up(self, count: int, top: Optional[int] = None) -> None:
        top = self.top if top is None else top
        blank = self._blank()
        for _ in range(min(count, self.bottom - top + 1)):
            line = self.lines.pop(top)
            if top == 0 and not self.alternate:
                self.history.append(line)
                self.history_total += 1
            self.lines.insert(self.bottom, self._blank_line(blank))
        self.dirty.update(range(top, self.bottom + 1))

    def _scroll_down(self, count: int, top: Optional[int] = None) -> None:
        top = self.top if top is None else top
        blank = self._blank()
        for _ in range(min(count, self.bottom - top + 1)):
            self.lines.pop(self.bottom)
            self.lines.insert(top, self._blank_line(blank))
        self.dirty.update(range(top, self.bottom + 1))

    def _move(self, x: int, y: int) -> None:
        self._wrap_pending = False
        self.x = min(max(x, 0), self.cols - 1)
        low, high = (self.top, self.bottom) if self._origin else (0, self.rows - 1)
        self.y = min(max(y, low), high)

    def _save_cursor(self) -> None:
        self._saved[self.alternate] = (self.x, self.y, self.style, self._origin,
                                       list(self._graphics), self._shift)

    def _restore_cursor(self) -> None:
        saved = self._saved.get(self.alternate)
        if saved is None:
            self._move(0, 0)
            return
        x, y, self.style, self._origin, graphics, self._shift = saved
        self._graphics = list(graphics)
        self._wrap_pending = False
        self.x, self.y = min(x, self.cols - 1), min(y, self.rows - 1)

    # ── Control sequences ───────────────────────────────────────────────────

    def _numbers(self, text: str) -> list[int]:
        numbers = []
        for part in text.split(";"):
            digits = part.split(":")[0]
            numbers.append(int(digits) if digits.isdigit() else 0)
        return numbers

    def _csi(self, final: str) -> None:
        params = self._params
        private = params[:1] if params[:1] in "?><=" else ""
        if private:
            params = params[1:]
        if self._intermediate:
            if final == "p" and self._intermediate == "!":
                self._soft_reset()
            return  # Cursor shapes, window reports and the like: not ours.
        if final == "m" and not private:
            self._sgr(params)
            return
        numbers = self._numbers(params)
        first = numbers[0]
        count = max(first, 1)
        second = numbers[1] if len(numbers) > 1 else 0

        if final in "hl":
            for code in numbers:
                self._set_mode(private, code, final == "h")
        elif private:
            if final == "c" and private == ">":
                self.responses.append("\x1b[>0;0;0c")
        elif final == "A":
            self._move(self.x, max(self.y - count, self.top if self.y >= self.top else 0))
        elif final in "Be":
            limit = self.bottom if self.y <= self.bottom else self.rows - 1
            self._move(self.x, min(self.y + count, limit))
        elif final in "Ca":
            self._move(self.x + count, self.y)
        elif final == "D":
            self._move(self.x - count, self.y)
        elif final == "E":
            self._move(0, min(self.y + count, self.rows - 1))
        elif final == "F":
            self._move(0, max(self.y - count, 0))
        elif final in "G`":
            self._move(count - 1, self.y)
        elif final == "d":
            self._move(self.x, count - 1 + (self.top if self._origin else 0))
        elif final in "Hf":
            self._move(max(second, 1) - 1, count - 1 + (self.top if self._origin else 0))
        elif final == "I":
            self._move(min(self.cols - 1, (self.x // 8 + count) * 8), self.y)
        elif final == "Z":
            self._move(max(0, ((self.x + 7) // 8 - count) * 8), self.y)
        elif final == "J":
            self._erase_display(first)
        elif final == "K":
            self._erase_line(first)
        elif final == "L":
            if self.top <= self.y <= self.bottom:
                self._scroll_down(count, top=self.y)
                self._move(0, self.y)
        elif final == "M":
            if self.top <= self.y <= self.bottom:
                self._scroll_up_from(self.y, count)
                self._move(0, self.y)
        elif final == "P":
            line = self.lines[self.y]
            del line[self.x:self.x + count]
            line.extend([self._blank()] * (self.cols - len(line)))
            self._touch()
        elif final == "@":
            line = self.lines[self.y]
            line[self.x:self.x] = [self._blank()] * min(count, self.cols - self.x)
            del line[self.cols:]
            self._touch()
        elif final == "X":
            end = min(self.x + count, self.cols)
            self.lines[self.y][self.x:end] = [self._blank()] * (end - self.x)
            self._touch()
        elif final == "S":
            self._scroll_up(count)
        elif final == "T":
            self._scroll_down(count)
        elif final == "b":
            if self._last_char:
                self._print(self._last_char * min(count, self.cols * self.rows))
        elif final == "r":
            top = count - 1
            bottom = (second or self.rows) - 1
            if 0 <= top < bottom < self.rows:
                self.top, self.bottom = top, bottom
                self._move(0, self.top if self._origin else 0)
        elif final == "s":
            self._save_cursor()
        elif final == "u":
            self._restore_cursor()
        elif final == "n":
            if first == 5:
                self.responses.append("\x1b[0n")
            elif first == 6:
                row = self.y - (self.top if self._origin else 0)
                self.responses.append(f"\x1b[{row + 1};{self.x + 1}R")
        elif final == "c":
            self.responses.append("\x1b[?1;2c")  # "A VT100 with advanced video."

    def _touch(self) -> None:
        self._wrap_pending = False
        self.dirty.add(self.y)

    def _scroll_up_from(self, top: int, count: int) -> None:
        """Delete ``count`` lines at ``top``; nothing goes to the history."""
        blank = self._blank()
        for _ in range(min(count, self.bottom - top + 1)):
            self.lines.pop(top)
            self.lines.insert(self.bottom, self._blank_line(blank))
        self.dirty.update(range(top, self.bottom + 1))

    def _erase_line(self, mode: int) -> None:
        line, blank = self.lines[self.y], self._blank()
        if mode == 0:
            line[self.x:] = [blank] * (self.cols - self.x)
        elif mode == 1:
            line[:self.x + 1] = [blank] * (self.x + 1)
        elif mode == 2:
            line[:] = [blank] * self.cols
        self._touch()

    def _erase_display(self, mode: int) -> None:
        blank = self._blank()
        if mode == 0:
            self._erase_line(0)
            rows = range(self.y + 1, self.rows)
        elif mode == 1:
            self._erase_line(1)
            rows = range(0, self.y)
        elif mode == 2:
            rows = range(self.rows)
        elif mode == 3:
            self.history.clear()
            self.history_cleared = True
            return
        else:
            return
        for row in rows:
            self.lines[row] = self._blank_line(blank)
        self.dirty.update(rows)
        self._wrap_pending = False

    def _set_mode(self, private: str, code: int, on: bool) -> None:
        if private != "?":
            if code == 4:
                self._insert = on
            return
        if code == 1:
            self.application_cursor = on
        elif code == 6:
            self._origin = on
            self._move(0, self.top if on else 0)
        elif code == 7:
            self._autowrap = on
        elif code == 25:
            self.cursor_visible = on
        elif code in (47, 1047, 1049):
            self._use_alternate(on, save_cursor=code == 1049)
        elif code == 2004:
            self.bracketed_paste = on

    def _use_alternate(self, on: bool, *, save_cursor: bool) -> None:
        if on == self.alternate:
            return
        if on:
            if save_cursor:
                self._save_cursor()
            self.alternate = True
            self._alt = [self._blank_line() for _ in range(self.rows)]
            self.lines = self._alt
        else:
            self.alternate = False
            self.lines = self._main
            if save_cursor:
                self._restore_cursor()
        self.top, self.bottom = 0, self.rows - 1
        self._wrap_pending = False
        self.dirty = set(range(self.rows))

    def _soft_reset(self) -> None:
        self.style = PLAIN
        self.top, self.bottom = 0, self.rows - 1
        self.cursor_visible = True
        self._origin = self._insert = False
        self._autowrap = True

    def _sgr(self, params: str) -> None:
        """Select graphic rendition: colours and text attributes."""
        style = self.style
        groups = params.split(";") if params else ["0"]
        index = 0
        while index < len(groups):
            group = groups[index]
            index += 1
            if ":" in group:  # 38:2::r:g:b and friends carry their own arguments.
                parts = group.split(":")
                code, rest = parts[0], [part for part in parts[1:] if part.isdigit()]
                if code in ("38", "48") and rest:
                    color = _extended_color(int(rest[0]), [int(part) for part in rest[1:]])
                    if color is not None:
                        style = replace(style, **{"fg" if code == "38" else "bg": color})
                elif code == "4":
                    style = replace(style, underline=bool(rest) and rest[0] != "0")
                continue
            code = int(group) if group.isdigit() else 0
            if code == 0:
                style = PLAIN
            elif code == 1:
                style = replace(style, bold=True)
            elif code == 2:
                style = replace(style, dim=True)
            elif code == 3:
                style = replace(style, italic=True)
            elif code == 4:
                style = replace(style, underline=True)
            elif code == 7:
                style = replace(style, reverse=True)
            elif code in (21, 22):
                style = replace(style, bold=False, dim=False)
            elif code == 23:
                style = replace(style, italic=False)
            elif code == 24:
                style = replace(style, underline=False)
            elif code == 27:
                style = replace(style, reverse=False)
            elif 30 <= code <= 37:
                style = replace(style, fg=code - 30)
            elif 40 <= code <= 47:
                style = replace(style, bg=code - 40)
            elif 90 <= code <= 97:
                style = replace(style, fg=code - 90 + 8)
            elif 100 <= code <= 107:
                style = replace(style, bg=code - 100 + 8)
            elif code == 39:
                style = replace(style, fg=None)
            elif code == 49:
                style = replace(style, bg=None)
            elif code in (38, 48):
                rest = [int(part) if part.isdigit() else 0 for part in groups[index:index + 4]]
                kind = rest[0] if rest else 0
                used = 2 if kind == 5 else 4 if kind == 2 else 1
                color = _extended_color(kind, rest[1:used])
                index += used
                if color is not None:
                    style = replace(style, **{"fg" if code == 38 else "bg": color})
        self.style = style

    # ── Size ────────────────────────────────────────────────────────────────

    def resize(self, cols: int, rows: int) -> None:
        """Change the grid's size. Rows that no longer fit go to the history."""
        cols, rows = max(2, cols), max(1, rows)
        if (cols, rows) == (self.cols, self.rows):
            return
        for buffer in (self._main, self._alt):
            for line in buffer:
                if len(line) > cols:
                    del line[cols:]
                else:
                    line.extend([(" ", PLAIN)] * (cols - len(line)))
        self.cols = cols

        surplus = len(self._main) - rows
        if surplus > 0:
            cursor = self.y if not self.alternate else rows
            # Blank rows under the cursor go first; then the top scrolls away.
            while surplus and len(self._main) - 1 > cursor and not any(
                    char.strip() for char, _style in self._main[-1]):
                self._main.pop()
                surplus -= 1
            for _ in range(surplus):
                self.history.append(self._main.pop(0))
                self.history_total += 1
                if not self.alternate:
                    self.y = max(0, self.y - 1)
            del self._alt[rows:]
        else:
            for buffer in (self._main, self._alt):
                buffer.extend(self._blank_line() for _ in range(rows - len(buffer)))
        self.rows = rows
        self.top, self.bottom = 0, rows - 1
        self.x, self.y = min(self.x, cols - 1), min(self.y, rows - 1)
        self._wrap_pending = False
        self.dirty = set(range(rows))


def _extended_color(kind: int, values: list[int]) -> Color:
    """The colour of an SGR 38/48: ``5;n`` from the palette, ``2;r;g;b`` direct."""
    if kind == 5 and values:
        return values[0] if 0 <= values[0] <= 255 else None
    if kind == 2 and len(values) >= 3:
        red, green, blue = (min(max(value, 0), 255) for value in values[-3:])
        return f"#{red:02x}{green:02x}{blue:02x}"
    return None


def palette_color(index: int, base: tuple[str, ...]) -> str:
    """``#rrggbb`` for palette entry ``index``: ``base`` supplies the first 16,
    then xterm's 6×6×6 colour cube and its 24 greys."""
    if index < 16:
        return base[index]
    if index < 232:
        index -= 16
        levels = [0 if step == 0 else 55 + 40 * step
                  for step in (index // 36, index // 6 % 6, index % 6)]
        return "#{:02x}{:02x}{:02x}".format(*levels)
    grey = 8 + 10 * (index - 232)
    return f"#{grey:02x}{grey:02x}{grey:02x}"


def style_runs(line: list[Cell], keep: int = 0) -> list[tuple[str, Style]]:
    """``line`` as runs of same-styled text, for drawing.

    Trailing unstyled blanks are dropped — so copied text has no ragged
    padding — except the first ``keep`` cells, which stay (the cursor may be
    sitting out there).
    """
    end = len(line)
    while end > keep and line[end - 1] == (" ", PLAIN):
        end -= 1
    runs: list[tuple[str, Style]] = []
    text, current = [], None
    for char, style in line[:end]:
        if style is not current and style != current:
            if text:
                runs.append(("".join(text), current))
            text, current = [], style
        text.append(char)
    if text:
        runs.append(("".join(text), current))
    return runs


# ── Keys ─────────────────────────────────────────────────────────────────────

_CURSOR_KEYS = {"Up": "A", "Down": "B", "Right": "C", "Left": "D", "Home": "H", "End": "F"}
_TILDE_KEYS = {"Insert": 2, "Delete": 3, "Prior": 5, "Next": 6,
               "F5": 15, "F6": 17, "F7": 18, "F8": 19, "F9": 20, "F10": 21,
               "F11": 23, "F12": 24}
_SS3_KEYS = {"F1": "P", "F2": "Q", "F3": "R", "F4": "S"}
_SIMPLE_KEYS = {"Return": "\r", "KP_Enter": "\r", "BackSpace": "\x7f", "Tab": "\t",
                "Escape": "\x1b"}


def encode_key(keysym: str, char: str = "", *, ctrl: bool = False, alt: bool = False,
               shift: bool = False, application_cursor: bool = False) -> str:
    """What a terminal sends for a key press, or ``""`` for a key it ignores.

    ``keysym`` is Tk's name for the key and ``char`` the text Tk says it types.
    Follows xterm: modified cursor and function keys carry the modifier as a
    parameter, Alt prefixes ESC, and Ctrl+letter is the control character.
    """
    modifier = 1 + shift + 2 * alt + 4 * ctrl
    if keysym in _CURSOR_KEYS:
        letter = _CURSOR_KEYS[keysym]
        if modifier > 1:
            return f"\x1b[1;{modifier}{letter}"
        return f"\x1b{'O' if application_cursor else '['}{letter}"
    if keysym in _TILDE_KEYS:
        number = _TILDE_KEYS[keysym]
        return f"\x1b[{number};{modifier}~" if modifier > 1 else f"\x1b[{number}~"
    if keysym in _SS3_KEYS:
        letter = _SS3_KEYS[keysym]
        return f"\x1b[1;{modifier}{letter}" if modifier > 1 else f"\x1bO{letter}"
    if keysym in ("ISO_Left_Tab",) or (keysym == "Tab" and shift):
        return "\x1b[Z"
    prefix = "\x1b" if alt and not ctrl else ""
    if keysym in _SIMPLE_KEYS:
        if keysym == "BackSpace" and ctrl:
            return prefix + "\x08"
        return prefix + _SIMPLE_KEYS[keysym]
    if ctrl and not alt:
        if keysym == "space":
            return "\x00"
        if len(keysym) == 1 and keysym.isalpha():
            return chr(ord(keysym.upper()) & 0x1F)
        control = {"bracketleft": "\x1b", "backslash": "\x1c", "bracketright": "\x1d",
                   "asciicircum": "\x1e", "underscore": "\x1f", "minus": "\x1f",
                   "slash": "\x1f", "at": "\x00", "2": "\x00", "6": "\x1e"}.get(keysym)
        if control is not None:
            return control
        return char if char and char < " " else ""
    # Ctrl+Alt is how AltGr arrives on Windows: the character is what was typed.
    if char and (char >= " " and char != "\x7f"):
        return prefix + char
    return ""


def encode_paste(text: str, bracketed: bool) -> str:
    """Clipboard text as a terminal sends it: Enter for every line break, and
    wrapped in paste brackets when the program on the other end asked for them
    (which is how a shell knows not to run a pasted newline)."""
    text = text.replace("\r\n", "\r").replace("\n", "\r")
    if bracketed:
        return "\x1b[200~" + text.replace("\x1b", "") + "\x1b[201~"
    return text
