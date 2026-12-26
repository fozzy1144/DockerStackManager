"""An interactive terminal: a remote shell drawn in a text widget.

:class:`core.terminal.Screen` does the thinking — it turns the shell's output
into a grid of styled cells. This widget is the two ends around it: a thread
that reads the SSH channel, and a :class:`tkinter.Text` that shows the grid with
its scrollback above it and turns key presses back into bytes.

The text widget always holds the scrollback's lines followed by exactly one
line per screen row. Rows are rewritten in place as the screen reports them
changed; a row that scrolls off the top is inserted above the screen's lines as
history. So scrolling back, selecting and copying are the text widget's own,
and nothing is redrawn that did not change.
"""

import codecs
import queue
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from typing import Callable, Optional

import customtkinter as ctk

from core.terminal import PLAIN, Screen, Style, encode_key, encode_paste, palette_color, style_runs
from gui import theme

BG = theme.INSET
FG = "#D4D7DE"
CURSOR = "#C6CBD6"
SELECT_BG = "#264F78"

#: The 16 named colours, tuned to sit on the app's near-black without glare.
PALETTE = (
    "#2B303B", "#F25C5F", "#3DD68C", "#F5B946", "#5B9BFF", "#C792EA", "#56C8D8", "#C9CED8",
    "#5C6475", "#FF7B7E", "#6BE5A8", "#FFD27A", "#8FB6FF", "#DDB3F5", "#86DDE8", "#F4F6FA",
)

_TICK_MS = 12
_MAX_PER_TICK = 256 * 1024
"""Bytes interpreted per tick, so a flood of output cannot freeze the window."""
_SCROLLBACK = 5000
_BLINK_MS = 560
_ALT = 0x20000 if sys.platform.startswith("win") else 0x8
_PAD_X, _PAD_Y = 10, 6


class TerminalView(tk.Frame):
    """A terminal bound to one shell channel.

    Build it, then :meth:`attach` a channel from
    :meth:`core.ssh_client.SSHClient.open_shell`. ``on_title`` is told when the
    shell renames the terminal; ``on_exit`` when the shell ends.
    """

    def __init__(self, parent, *, on_title: Optional[Callable[[str], None]] = None,
                 on_exit: Optional[Callable[[], None]] = None,
                 on_resize: Optional[Callable[[int, int], None]] = None):
        super().__init__(parent, bg=BG, bd=0, highlightthickness=0)
        self._on_title = on_title
        self._on_exit = on_exit
        self._on_resize = on_resize
        self._channel = None
        self._incoming: "queue.Queue[Optional[bytes]]" = queue.Queue()
        self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self._closed = False
        self._tick_job: Optional[str] = None
        self._size_job: Optional[str] = None
        self._blink_job: Optional[str] = None
        self._blink_on = True
        self._focused = False
        self._follow = True
        self._history = 0
        """How many of the text widget's leading lines are scrollback."""
        self._seen_history = 0
        self._title = ""
        self._tags: dict[Style, str] = {}
        self._cursor_rows: set[int] = set()
        """Rows drawn with room for the cursor, to be redrawn once it leaves."""

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self._font = tkfont.Font(font=theme.scaled_mono(self, 13))
        self._bold = tkfont.Font(font=theme.scaled_mono(self, 13))
        self._bold.configure(weight="bold")
        self._char_w = max(1, self._font.measure("0"))
        self._line_h = max(1, self._font.metrics("linespace"))

        self.screen = Screen(80, 24, history=_SCROLLBACK)
        self.text = tk.Text(
            self, wrap="none", font=self._font, bg=BG, fg=FG, bd=0, relief="flat",
            highlightthickness=0, padx=_PAD_X, pady=_PAD_Y, insertwidth=0, undo=False,
            selectbackground=SELECT_BG, selectforeground="#FFFFFF", inactiveselectbackground=SELECT_BG,
            cursor="xterm", spacing1=0, spacing3=0, takefocus=1,
        )
        self.text.grid(row=0, column=0, sticky="nsew")
        self._scrollbar = ctk.CTkScrollbar(
            self, command=self._scroll_command, fg_color=BG, width=12,
            button_color=theme.SURFACE_3, button_hover_color=theme.BORDER_STRONG)
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 2), pady=4)
        self.text.configure(yscrollcommand=self._on_yview)
        self.text.insert("1.0", "\n" * (self.screen.rows - 1))

        self.text.tag_configure("cursor", background=CURSOR, foreground=BG)
        self.text.tag_configure("cursor_idle", borderwidth=1, relief="solid")
        self.text.tag_configure("notice", foreground=theme.TEXT_3)
        self.text.tag_raise("sel")

        self.text.bind("<Key>", self._on_key)
        self.text.bind("<Configure>", self._on_configure)
        self.text.bind("<FocusIn>", lambda _e: self._set_focus(True))
        self.text.bind("<FocusOut>", lambda _e: self._set_focus(False))
        self.text.bind("<Button-3>", self._on_right_click)
        self.text.bind("<Button-2>", lambda _e: (self.paste(), "break")[1])
        self.text.bind("<MouseWheel>", lambda _e: self.after_idle(self._note_scroll))
        for sequence in ("<<Paste>>", "<<Cut>>", "<<Clear>>", "<<Undo>>", "<<Redo>>",
                         "<<PasteSelection>>"):
            self.text.bind(sequence, lambda _e: "break")

    # ── Session ─────────────────────────────────────────────────────────────

    def attach(self, channel) -> None:
        """Start showing ``channel``, a shell on a pseudo-terminal."""
        self._channel = channel
        self._closed = False
        try:
            channel.resize_pty(width=self.screen.cols, height=self.screen.rows)
        except Exception:  # noqa: BLE001 — a size the shell learns late is fine.
            pass
        threading.Thread(target=self._read, args=(channel,), daemon=True).start()
        self._schedule_tick()

    def _read(self, channel) -> None:
        """Reader thread: hand everything the shell sends to the UI thread."""
        try:
            while True:
                data = channel.recv(32768)
                if not data:
                    break
                self._incoming.put(data)
        except Exception:  # noqa: BLE001 — any failure here means the shell is gone.
            pass
        self._incoming.put(None)

    @property
    def alive(self) -> bool:
        return self._channel is not None and not self._closed

    @property
    def title(self) -> str:
        return self._title

    def send(self, data: str) -> None:
        """Send ``data`` to the shell as if typed."""
        if not self.alive or not data:
            return
        try:
            self._channel.sendall(data.encode("utf-8"))
        except Exception:  # noqa: BLE001
            self._incoming.put(None)
        self._follow = True
        self._wake_cursor()

    def paste(self) -> None:
        try:
            content = self.clipboard_get()
        except tk.TclError:
            return
        self.send(encode_paste(content, self.screen.bracketed_paste))

    def copy(self) -> bool:
        """Copy the selection, if there is one. Returns whether there was."""
        try:
            selected = self.text.get("sel.first", "sel.last")
        except tk.TclError:
            return False
        if selected:
            self.clipboard_clear()
            self.clipboard_append(selected)
        return bool(selected)

    def clear(self) -> None:
        """Drop the scrollback and ask the shell to redraw (as Ctrl+L does)."""
        self.screen.feed("\x1b[3J")
        self.send("\x0c")
        self._render()

    def focus_terminal(self) -> None:
        self.text.focus_set()

    def close(self) -> None:
        """End the shell. Safe to call more than once."""
        self._closed = True
        channel, self._channel = self._channel, None
        if channel is not None:
            try:
                channel.close()
            except Exception:  # noqa: BLE001
                pass

    def destroy(self) -> None:
        self.close()
        for job in (self._tick_job, self._size_job, self._blink_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._tick_job = self._size_job = self._blink_job = None
        super().destroy()

    # ── Output ──────────────────────────────────────────────────────────────

    def _schedule_tick(self) -> None:
        if self._tick_job is None:
            try:
                self._tick_job = self.after(_TICK_MS, self._tick)
            except tk.TclError:
                pass

    def _tick(self) -> None:
        self._tick_job = None
        ended = False
        budget = _MAX_PER_TICK
        chunks = []
        while budget > 0:
            try:
                data = self._incoming.get_nowait()
            except queue.Empty:
                break
            if data is None:
                ended = True
                break
            chunks.append(data)
            budget -= len(data)
        if chunks:
            self.feed(self._decoder.decode(b"".join(chunks)))
        if ended:
            self._ended()
            return
        if self.alive:
            self._schedule_tick()

    def feed(self, text: str) -> None:
        """Interpret ``text`` as output from the shell, and draw the result."""
        screen = self.screen
        screen.feed(text)
        if screen.responses:
            replies, screen.responses = "".join(screen.responses), []
            if self.alive:
                try:
                    self._channel.sendall(replies.encode("utf-8"))
                except Exception:  # noqa: BLE001
                    pass
        if screen.title != self._title:
            self._title = screen.title
            if self._on_title is not None:
                self._on_title(self._title)
        screen.bell = False
        self._render()

    def _ended(self) -> None:
        self._closed = True
        self._render()
        last = self._history + self.screen.rows
        self.text.insert(f"{last}.end", "\n[Session ended]", "notice")
        self.text.see("end")
        if self._on_exit is not None:
            self._on_exit()

    def _render(self) -> None:
        """Bring the text widget in line with the screen."""
        screen, text = self.screen, self.text
        if screen.history_cleared:
            screen.history_cleared = False
            if self._history:
                text.delete("1.0", f"{self._history + 1}.0")
            self._history = 0
            self._seen_history = screen.history_total

        fresh = screen.history_total - self._seen_history
        if fresh > 0:
            self._seen_history = screen.history_total
            lines = list(screen.history)[-min(fresh, len(screen.history)):]
            pieces: list = []
            for line in lines:
                for chunk, style in style_runs(line):
                    pieces += [chunk, self._tag(style)]
                pieces += ["\n", ""]
            text.insert(f"{self._history + 1}.0", *pieces)
            self._history += len(lines)
            surplus = self._history - _SCROLLBACK
            if surplus > 0:
                text.delete("1.0", f"{surplus + 1}.0")
                self._history -= surplus

        cursor_row = screen.y if screen.cursor_visible else -1
        rows = screen.dirty | ({screen.y} if cursor_row >= 0 else set())
        rows |= self._cursor_rows
        for row in sorted(rows):
            if row >= screen.rows:
                continue
            number = self._history + row + 1
            keep = screen.x + 1 if row == cursor_row else 0
            pieces = []
            for chunk, style in style_runs(screen.lines[row], keep):
                pieces += [chunk, self._tag(style)]
            text.delete(f"{number}.0", f"{number}.end")
            if pieces:
                text.insert(f"{number}.0", *pieces)
        screen.dirty.clear()
        self._cursor_rows = {screen.y} if cursor_row >= 0 else set()
        self._place_cursor()
        if self._follow:
            text.yview_moveto(1.0)

    def _place_cursor(self) -> None:
        text, screen = self.text, self.screen
        text.tag_remove("cursor", "1.0", "end")
        text.tag_remove("cursor_idle", "1.0", "end")
        if not screen.cursor_visible or self._closed:
            return
        line = screen.lines[screen.y]
        column = sum(len(char) for char, _style in line[:screen.x])
        index = f"{self._history + screen.y + 1}.{column}"
        if not self._focused:
            text.tag_add("cursor_idle", index)
        elif self._blink_on:
            text.tag_add("cursor", index)

    def _tag(self, style: Style) -> str:
        """The text tag that draws ``style``, made the first time it is needed."""
        if style is PLAIN or style == PLAIN:
            return ""
        name = self._tags.get(style)
        if name is not None:
            return name
        name = self._tags[style] = f"s{len(self._tags)}"
        fg = FG if style.fg is None else self._color(style.fg)
        bg = BG if style.bg is None else self._color(style.bg)
        if style.reverse:
            fg, bg = bg, fg
        if style.dim:
            fg = theme.blend(fg, bg, 0.45)
        options: dict = {"foreground": fg}
        if bg != BG:
            options["background"] = bg
        if style.bold:
            options["font"] = self._bold
        if style.underline:
            options["underline"] = True
        self.text.tag_configure(name, **options)
        self.text.tag_raise("cursor")
        self.text.tag_raise("sel")
        return name

    @staticmethod
    def _color(color) -> str:
        return color if isinstance(color, str) else palette_color(color, PALETTE)

    # ── Cursor ──────────────────────────────────────────────────────────────

    def _set_focus(self, focused: bool) -> None:
        self._focused = focused
        self._wake_cursor()

    def _wake_cursor(self) -> None:
        """Show the cursor solid now, and restart its blink."""
        self._blink_on = True
        if self._blink_job is not None:
            self.after_cancel(self._blink_job)
            self._blink_job = None
        try:
            self._place_cursor()
            if self._focused and not self._closed:
                self._blink_job = self.after(_BLINK_MS, self._blink)
        except tk.TclError:
            pass

    def _blink(self) -> None:
        self._blink_job = None
        if not self._focused or self._closed:
            return
        self._blink_on = not self._blink_on
        try:
            self._place_cursor()
            self._blink_job = self.after(_BLINK_MS, self._blink)
        except tk.TclError:
            pass

    # ── Size and scrolling ──────────────────────────────────────────────────

    def _on_configure(self, _event) -> None:
        if self._size_job is not None:
            self.after_cancel(self._size_job)
        self._size_job = self.after(60, self._fit)

    def _fit(self) -> None:
        """Resize the grid to the widget, and tell the shell."""
        self._size_job = None
        cols = (self.text.winfo_width() - 2 * _PAD_X) // self._char_w
        room = self.text.winfo_height() - 2 * _PAD_Y
        rows = room // self._line_h
        if cols < 2 or rows < 1:
            return
        # Give the leftover height to the padding, so the view holds a whole
        # number of rows: otherwise a sliver of scrollback shows above a
        # full-screen program.
        pad = _PAD_Y + (room - rows * self._line_h) // 2
        if int(self.text.cget("pady")) != pad:
            self.text.configure(pady=pad)
        if (cols, rows) == (self.screen.cols, self.screen.rows):
            return
        before = self.screen.rows
        self.screen.resize(cols, rows)
        # Keep exactly one line per row after the scrollback. Which lines go
        # does not matter: every row is redrawn below, and rows the resize
        # pushed off the top arrive there as new history.
        last = self._history + before
        if rows > before:
            self.text.insert(f"{last}.end", "\n" * (rows - before))
        else:
            self.text.delete(f"{last - (before - rows)}.end", f"{last}.end")
        if self.alive:
            try:
                self._channel.resize_pty(width=cols, height=rows)
            except Exception:  # noqa: BLE001
                pass
        if self._on_resize is not None:
            self._on_resize(cols, rows)
        self._render()

    def _scroll_command(self, *args) -> None:
        self.text.yview(*args)
        self._note_scroll()

    def _on_yview(self, first: str, last: str) -> None:
        self._scrollbar.set(first, last)

    def _note_scroll(self) -> None:
        """Stop following new output once the user scrolls up; resume at the end."""
        try:
            self._follow = self.text.yview()[1] >= 0.999
        except tk.TclError:
            pass

    # ── Keyboard and mouse ──────────────────────────────────────────────────

    def _on_key(self, event) -> str:
        keysym = event.keysym
        state = event.state if isinstance(event.state, int) else 0
        ctrl, shift, alt = bool(state & 0x4), bool(state & 0x1), bool(state & _ALT)
        lowered = keysym.lower()
        if ctrl and shift and lowered == "c":
            self.copy()
        elif (ctrl and lowered == "v") or (shift and keysym == "Insert"):
            self.paste()
        elif ctrl and not shift and not alt and lowered == "c" and self.copy():
            self.text.tag_remove("sel", "1.0", "end")  # Next Ctrl+C interrupts.
        elif shift and keysym in ("Prior", "Next"):
            self.text.yview_scroll(-1 if keysym == "Prior" else 1, "pages")
            self._note_scroll()
        else:
            data = encode_key(keysym, event.char or "", ctrl=ctrl, alt=alt, shift=shift,
                              application_cursor=self.screen.application_cursor)
            if data:
                self.text.tag_remove("sel", "1.0", "end")
                self.send(data)
                self.text.yview_moveto(1.0)
        return "break"

    def _on_right_click(self, _event) -> str:
        """As in Windows Terminal: copy a selection, otherwise paste."""
        if self.copy():
            self.text.tag_remove("sel", "1.0", "end")
        else:
            self.paste()
        self.text.focus_set()
        return "break"
