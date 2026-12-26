"""A strip of tabs, drawn on one canvas.

Drawn rather than built from buttons for two reasons: redrawing a canvas does
not flicker the way destroying and recreating widgets does, and a tab needs
things a button cannot do — the close mark that appears only under the pointer,
the dot that stands in for it while a file has unsaved changes, and an active
tab that runs into the pane below it instead of floating above.
"""

import tkinter as tk
from dataclasses import dataclass
from typing import Callable

from gui import theme

_HEIGHT = 34
_MAX_TITLE = 200
_MIN_WIDTH = 96


@dataclass(frozen=True, slots=True)
class Tab:
    key: str
    title: str
    modified: bool = False
    icon: str = ""
    """An icon name from the theme, or none."""
    color: str = theme.TEXT_3
    """The icon's colour."""


class TabStrip(tk.Canvas):
    """Tabs along the top of a pane.

    ``bg`` is the strip itself and ``active_bg`` the pane underneath, which the
    active tab is painted in so the two read as one surface. Click selects;
    the close mark, or a middle click anywhere on a tab, closes.
    """

    def __init__(self, parent, *, on_select: Callable[[str], None],
                 on_close: Callable[[str], None], bg: str = theme.SURFACE,
                 active_bg: str = theme.INSET):
        self._scale = theme.widget_scale(parent)
        super().__init__(parent, bg=bg, highlightthickness=0, bd=0, width=1,
                         height=round(_HEIGHT * self._scale))
        self._on_select = on_select
        self._on_close = on_close
        self._active_bg = active_bg
        self._tabs: list[Tab] = []
        self._active = ""
        self._hover = ""
        self._hover_close = False
        self._offset = 0
        self._reveal = False
        self._boxes: list[tuple[int, int, int, str]] = []
        """``(left, right, close_left, key)`` for each tab on show."""

        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Motion>", lambda event: self._point(*self._at(event.x)))
        self.bind("<Leave>", lambda _e: self._point("", False))
        self.bind("<ButtonPress-1>", self._on_click)
        self.bind("<ButtonPress-2>", self._on_middle_click)
        self.bind("<MouseWheel>", self._on_wheel)

    def show(self, tabs: list[Tab], active: str) -> None:
        """Replace the tabs, scrolling the active one into view."""
        self._tabs = list(tabs)
        self._active = active
        self._reveal = True
        self._draw()

    # ── Drawing ─────────────────────────────────────────────────────────────

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _draw(self) -> None:
        self.delete("all")
        px = self._px
        width, height = self.winfo_width(), self.winfo_height()
        middle = height // 2
        font = theme.tk_font(self, "small")
        icons = theme.icon_font(self, 10)
        marks = theme.icon_font(self, 8)

        spans = []
        x = 0
        for tab in self._tabs:
            title = theme.fit_text(tab.title, px(_MAX_TITLE), font.measure)
            tab_width = max(px(_MIN_WIDTH), px(14) + (px(21) if tab.icon else 0)
                            + font.measure(title) + px(10) + px(18) + px(6))
            spans.append((x, x + tab_width, tab, title))
            x += tab_width

        if self._reveal:
            self._reveal = False
            for left, right, tab, _title in spans:
                if tab.key == self._active:
                    if left < self._offset:
                        self._offset = left
                    elif right > self._offset + width:
                        self._offset = right - width
        self._offset = max(0, min(self._offset, x - width))

        self.create_line(0, height - 1, width, height - 1, fill=theme.BORDER)
        self._boxes = []
        for start, end, tab, title in spans:
            left, right = start - self._offset, end - self._offset
            if right < 0 or left > width:
                continue
            active = tab.key == self._active
            hovered = tab.key == self._hover
            if active:
                self.create_rectangle(left, 0, right, height, width=0, fill=self._active_bg)
                self.create_rectangle(left, 0, right, px(2), width=0, fill=theme.ACCENT)
            elif hovered:
                self.create_rectangle(left, 0, right, height - 1, width=0, fill=theme.SURFACE_2)
            self.create_line(right - 1, 0, right - 1, height if active else height - 1,
                             fill=theme.BORDER)

            x = left + px(14)
            if tab.icon:
                self.create_text(x + px(6), middle, font=icons, fill=tab.color,
                                 text=theme.icon(tab.icon))
                x += px(21)
            self.create_text(x, middle, anchor="w", font=font, text=title,
                             fill=theme.TEXT if active else theme.TEXT_2)

            mark_x = right - px(6) - px(9)
            on_mark = hovered and self._hover_close
            if on_mark:
                self.create_rectangle(mark_x - px(9), middle - px(9), mark_x + px(9),
                                      middle + px(9), width=0, fill=theme.SURFACE_3)
            if tab.modified and not on_mark:
                radius = px(3.5)
                self.create_oval(mark_x - radius, middle - radius, mark_x + radius,
                                 middle + radius, width=0,
                                 fill=theme.TEXT if active else theme.TEXT_2)
            elif active or hovered:
                self.create_text(mark_x, middle, font=marks, text=theme.icon("close"),
                                 fill=theme.TEXT if on_mark else theme.TEXT_3)
            self._boxes.append((left, right, mark_x - px(10), tab.key))

    # ── Pointer ─────────────────────────────────────────────────────────────

    def _at(self, x: int) -> tuple[str, bool]:
        """The tab under ``x`` and whether that is its close mark."""
        for left, right, close_left, key in self._boxes:
            if left <= x < right:
                return key, x >= close_left
        return "", False

    def _point(self, key: str, on_close: bool) -> None:
        if (key, on_close) != (self._hover, self._hover_close):
            self._hover, self._hover_close = key, on_close
            self._draw()

    def _on_click(self, event) -> None:
        key, on_close = self._at(event.x)
        if key:
            (self._on_close if on_close else self._on_select)(key)

    def _on_middle_click(self, event) -> None:
        key, _on_close = self._at(event.x)
        if key:
            self._on_close(key)

    def _on_wheel(self, event) -> str:
        self._offset -= round(event.delta / 120 * self._px(60))
        self._draw()
        return "break"
