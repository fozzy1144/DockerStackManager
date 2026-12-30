"""Sidebar list of configured hosts, drawn as selectable cards on one canvas.

The list used to be a scrollable frame of widgets: every card a frame holding
labels, a switch and two buttons, each of those a native child window or three.
Scrolling moved a few hundred windows at once and Windows repainted them one
after another, which showed as tearing — worse whenever a hover animation was
recolouring a card as it slid under the pointer.

Here the whole list is canvas items instead. A canvas composes its items off
screen and puts the finished frame up in one copy, so scrolling, hover fades and
the switch animation cannot tear whatever the list is doing. The cost is that
hit-testing, hover and the scrollbar are done by hand below.

Hosts can be filed under groups: ungrouped hosts come first, then each group
under a header that collapses it. A host is dragged to another place or group,
and a header to another place among the groups; the list only reports where the
thing was dropped, and the owner (see :mod:`models.groups`) does the moving.
"""

import math
import time
import tkinter as tk
from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Callable, Optional

from core import distro
from gui import theme
from models.groups import Group, color_of
from models.host import UPDATES_FAILED, UPDATES_UNKNOWN, Host

HostAction = Callable[[Host], None]
MoveHost = Callable[[Host, str, Optional[Host]], None]
"""(host, group name or "" for none, the host it goes ahead of or None for last)"""
MoveGroup = Callable[[str, Optional[str]], None]
"""(group name, the group it goes ahead of or None for last)"""
GroupAction = Callable[[str, str, Optional[Host]], None]
"""(``new`` | ``edit`` | ``delete`` | ``toggled``, group name, host to file under a new group)"""

_HOVER = theme.tint(theme.SURFACE_3, 0.6, theme.SIDEBAR)
_GHOST = theme.tint(theme.ACCENT, 0.30, theme.SURFACE_3)
_REMOVE_HOVER = theme.tint(theme.DANGER, 0.25, theme.SURFACE_2)

# Layout, in the same logical pixels CustomTkinter uses; scaled when drawn.
_GUTTER = 8
"""Strip on the trailing edge that the cards leave free for the scrollbar."""
_GAP = 4
_RADIUS = 10
_PAD = 9
_CARD_TEXT_X = 52
_TILE = 28
_DOT = 7
_HALO = 15
_SWITCH_W, _SWITCH_H, _KNOB = 28, 15, 11
_TOOL = 26
_THUMB = 4
_THUMB_MIN = 32
_FADE = 18
"""Depth of the soft edge where cards scroll out of view."""
_HEADER = 30
_HEADER_GAP = 6
"""Extra space above a group header, setting it off from what came before."""
_DRAG_SLOP = 6
"""How far a press must travel before it is a drag rather than a click."""
_EDGE = 30
"""Depth of the strip at each end that scrolls the list while dragging."""

_WHEEL_PX = 60
"""Distance one wheel notch travels."""
_SCROLL_TAU = 0.055
"""Seconds for the distance left in a scroll to fall to about a third."""
_FRAME_MS = 8
_SWITCH_STEPS = 6
"""Track colours pre-rendered between off and on for the switch's crossfade."""
_PULSE_MS = 1400
_PULSE_STEPS = 8
"""Halo strengths pre-rendered for the "working" pulse around a host's marker."""

_TIPS = {
    "switch": "Include in “Check for updates” and “Update all hosts”",
    "edit": "Edit host",
    "remove": "Remove host",
}


class _CardState:
    """What a card is showing mid-animation. Outlives redraws, so a refresh that
    lands halfway through a hover fade carries on from the colour on screen."""

    __slots__ = ("fill", "knob", "knob_target")

    def __init__(self, included: bool):
        self.fill = theme.SIDEBAR
        self.knob = self.knob_target = 1.0 if included else 0.0


@dataclass(slots=True)
class _Card:
    """One drawn card: where it is, and the canvas items that change later."""

    host: Host
    state: _CardState
    top: int
    bottom: int
    right: int
    name_limit: int
    name_limit_hovered: int
    background: int = 0
    name: int = 0
    track: int = 0
    knob: int = 0
    ring: int = 0
    """The gap between the status dot and the icon it sits on."""
    halo: int = 0
    """The pulsing ring behind the dot while the host is working, else 0."""
    track_x: int = 0
    tools: dict[str, tuple[int, int]] = field(default_factory=dict)
    """part -> (hover background item, glyph item)"""
    boxes: dict[str, tuple[int, int, int, int]] = field(default_factory=dict)
    """part -> its clickable rectangle, in canvas coordinates"""


@dataclass(slots=True)
class _Header:
    """One drawn group header."""

    group: Group
    top: int
    bottom: int
    right: int
    background: int = 0
    """Hover wash behind the header, hidden until the pointer is over it."""


@dataclass(slots=True)
class _Section:
    """A run of the list: the ungrouped hosts (no header), or one group."""

    name: str
    header: Optional[_Header]
    cards: list[_Card]
    bottom: int = 0


class HostList(tk.Canvas):
    """Scrollable host cards.

    :meth:`set_hosts` replaces the list; :meth:`refresh` re-reads every host and
    redraws. A redraw is a few hundred canvas calls shown as one frame, so it is
    cheap enough to run once per host as a parallel update check reports in.
    """

    def __init__(
        self,
        parent,
        *,
        on_select: HostAction,
        on_edit: HostAction,
        on_remove: HostAction,
        on_toggle: Optional[HostAction] = None,
        on_activate: Optional[HostAction] = None,
        on_move_host: Optional[MoveHost] = None,
        on_move_group: Optional[MoveGroup] = None,
        on_group: Optional[GroupAction] = None,
    ):
        super().__init__(parent, bg=theme.SIDEBAR, highlightthickness=0, bd=0,
                         width=1, height=1, yscrollincrement=1, takefocus=0)
        self._on_select = on_select
        self._on_edit = on_edit
        self._on_remove = on_remove
        self._on_toggle = on_toggle
        self._on_activate = on_activate
        self._on_move_host = on_move_host
        self._on_move_group = on_move_group
        self._on_group = on_group

        self._hosts: list[Host] = []
        self._groups: list[Group] = []
        self._headers: list[_Header] = []
        self._sections: list[_Section] = []
        self._active: Optional[Host] = None
        self._connected: Optional[Host] = None
        self._marks: dict[int, tuple[str, bool]] = {}
        """id(host) -> (identity colour, still working) during a bulk run."""
        self._pulse_job: Optional[str] = None
        self._states: dict[int, _CardState] = {}
        self._cards: list[_Card] = []
        self._tops: list[int] = []
        self._by_host: dict[int, _Card] = {}

        self._scale = 1.0
        self._drawn_for: tuple = ()
        self._content = 0
        self._offset = 0.0
        self._target = 0.0
        self._origin = 0
        self._scroll_job: Optional[str] = None
        self._scroll_clock = 0.0
        self._reveal_pending = False

        self._pointer: Optional[tuple[int, int]] = None
        self._hover: tuple[Optional[_Card], str] = (None, "")
        self._pressed: Optional[tuple[Host, str]] = None
        self._press: Optional[tuple[str, object, int, int]] = None
        """A press on a card or header that is a click until it travels: what
        was pressed (``host`` or ``group``), the host or group name, and where."""
        self._reorder: Optional[tuple[str, object]] = None
        """What is being dragged to a new place, while a drag is under way."""
        self._drop: Optional[tuple] = None
        self._edge_job: Optional[str] = None
        self._reorder_ended = 0.0
        self._hover_header: Optional[_Header] = None
        self._dragging = False
        self._drag_grab = 0.0

        self._thumb = 0
        self._fades: tuple[int, int] = (0, 0)
        self._thumb_color = theme.SIDEBAR
        self._thumb_job: Optional[str] = None

        self._animations: dict[tuple, tuple[float, float, Callable[[float], None]]] = {}
        self._animation_job: Optional[str] = None
        self._ellipsis_cache: dict[tuple, str] = {}
        self._menu: Optional[tk.Menu] = None
        self._tip = theme.FloatingTip(self)

        self.bind("<Configure>", self._on_configure)
        self.bind("<Motion>", self._on_motion)
        self.bind("<B1-Motion>", self._on_motion)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<Double-ButtonPress-1>", lambda e: self._on_press(e, double=True))
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Button-3>", self._on_menu)
        self.bind("<MouseWheel>", self._on_wheel)
        self.bind("<Escape>", lambda _event: self._finish_reorder(commit=False))

    # ── Public API ──────────────────────────────────────────────────────────

    def set_hosts(self, hosts: list[Host], groups: Optional[list[Group]] = None) -> None:
        """Replace the list. Call when a host is added, removed, edited or moved.

        ``groups`` are the sections to draw, in order; a host whose ``group``
        is not among them is shown with the ungrouped ones.
        """
        self._finish_reorder(commit=False)
        self._hosts = list(hosts)
        self._groups = list(groups or [])
        alive = {id(host) for host in self._hosts}
        self._states = {key: state for key, state in self._states.items() if key in alive}
        self._redraw()

    def set_active(self, host: Optional[Host]) -> None:
        """Highlight ``host`` as the selected one, scrolling it into view."""
        changed = host is not self._active
        self._active = host
        self._redraw()
        if changed:
            self._reveal_pending = True
            self._reveal_active()

    def set_connected(self, host: Optional[Host]) -> None:
        """Mark which host, if any, holds the live session."""
        self._connected = host
        self._redraw()

    def refresh(self) -> None:
        """Re-read every host and redraw its card."""
        self._redraw()

    def mark(self, host: Host, color: str, *, working: bool) -> None:
        """Show ``host`` in its identity ``color`` — the one its log lines carry.

        While ``working`` the marker pulses; afterwards it stays, steady, until
        :meth:`clear_marks`, so a finished host can still be matched to its output.
        """
        self._marks[id(host)] = (color, working)
        self._redraw()

    def clear_marks(self) -> None:
        """Drop every identity colour: the bulk run is over."""
        self._marks.clear()
        self._redraw()

    # ── Drawing ─────────────────────────────────────────────────────────────

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _redraw(self) -> None:
        self._tip.hide()
        self.delete("all")
        self._cards, self._tops, self._by_host = [], [], {}
        self._headers, self._sections = [], []
        self._hover = (None, "")
        self._hover_header = None
        self._thumb, self._fades = 0, (0, 0)
        width = self.winfo_width()
        if width <= 1:
            return  # Not laid out yet; <Configure> draws once there is a size.
        self._scale = theme.widget_scale(self)
        self._drawn_for = (width, self._scale)

        def cards(hosts: list[Host], y: int) -> tuple[list[_Card], int]:
            drawn = []
            for host in hosts:
                card = self._draw_card(host, y, width)
                drawn.append(card)
                self._cards.append(card)
                self._tops.append(card.top)
                self._by_host[id(host)] = card
                y = card.bottom + self._px(_GAP)
            return drawn, y

        named = {group.name for group in self._groups}
        loose, y = cards([host for host in self._hosts if host.group not in named], 0)
        self._sections.append(_Section("", None, loose, y))
        for group in self._groups:
            members = [host for host in self._hosts if host.group == group.name]
            if y:
                y += self._px(_HEADER_GAP)
            header = self._draw_header(group, len(members), y, width)
            self._headers.append(header)
            y = header.bottom + self._px(_GAP)
            drawn: list[_Card] = []
            if not group.collapsed:
                drawn, y = cards(members, y)
                if not members:
                    y = self._draw_group_hint(y)
            self._sections.append(_Section(group.name, header, drawn, y))
        if not self._hosts and not self._groups:
            y = self._draw_empty_hint(width)
        self._content = y

        self._fades = (self.create_image(0, 0, anchor="nw", state="hidden"),
                       self.create_image(0, 0, anchor="sw", state="hidden"))
        self._thumb = self.create_line(
            0, 0, 0, 0, width=self._px(_THUMB), capstyle="round",
            fill=self._thumb_color, state="hidden",
        )
        self._fit_scroll()
        # Settle every card on its resting colour — the one that was selected a
        # moment ago fades out — then let the pointer claim the one it is over.
        for card in self._cards:
            self._paint_card(card, hovered=False)
        self._update_hover()
        self._pulse(reschedule=False)
        if self._pulse_job is None and any(card.halo for card in self._cards):
            self._pulse_job = self.after(_PULSE_MS // (2 * _PULSE_STEPS), self._pulse)
        if self._reorder is not None:
            self._reorder_to()  # A refresh mid-drag wiped the drop marker.

    def _draw_card(self, host: Host, top: int, width: int) -> _Card:
        px = self._px
        key = id(host)
        state = self._states.get(key)
        if state is None:
            state = self._states[key] = _CardState(host.include_in_bulk)
        active = host is self._active
        connected = host is self._connected

        update_text, update_color = _update_summary(host)
        name_h = px(theme.line_height("body_strong"))
        row_h = px(theme.line_height("caption"))
        rows = 1 + bool(host.os_pretty) + bool(update_text)
        height = 2 * px(_PAD) + name_h + rows * row_h + (px(2) if update_text else 0)
        right = width - px(_GUTTER)
        bottom = top + height

        switch_x = right - px(10) - px(_SWITCH_W)
        tool = px(_TOOL)
        remove_x = switch_x - px(6) - tool
        edit_x = remove_x - px(2) - tool
        text_x = px(_CARD_TEXT_X)
        card = _Card(
            host=host, state=state, top=top, bottom=bottom, right=right,
            name_limit=switch_x - px(8) - text_x,
            name_limit_hovered=edit_x - px(6) - text_x,
            track_x=switch_x,
        )

        card.background = self.create_rectangle(0, top, right, bottom, width=0, fill=state.fill)
        radius = px(_RADIUS)
        masks = theme.corner_masks(self, radius, theme.SIDEBAR)
        for anchor, x, y in (("nw", 0, top), ("ne", right, top),
                             ("sw", 0, bottom), ("se", right, bottom)):
            self.create_image(x, y, image=masks[anchor], anchor=anchor)

        if active:
            # Selection marker: a slim accent bar on the leading edge.
            self.create_image(
                px(4), top + px(10), anchor="nw",
                image=theme.shape_image(self, px(3), height - 2 * px(10), px(1.5), theme.ACCENT),
            )

        name_y = top + px(_PAD) + name_h // 2
        # The host's own icon, on a wash of its own colour.
        tile = px(_TILE)
        tile_x = px(13)
        tile_y = top + px(_PAD) + max(0, (name_h + row_h - tile) // 2)
        color = color_of(host, self._groups)
        self.create_image(tile_x, tile_y, anchor="nw", image=theme.shape_image(
            self, tile, tile, px(8), color or theme.TEXT_2,
            alpha=0.22 if color else 0.09))
        self.create_text(tile_x + tile // 2, tile_y + tile // 2,
                         font=theme.icon_font(self, 12), text=theme.host_icon(host.icon),
                         fill=color or theme.TEXT_2)

        # The status dot rides the icon's corner, ringed in the card's colour.
        dot = px(_DOT)
        dot_x = tile_x + tile - px(2)
        dot_y = tile_y + tile - px(2)
        ring = dot + 2 * px(2)
        mark_color, working = self._marks.get(key, ("", False))
        if mark_color:
            # Mid bulk run the dot is the host's identity, matching its log lines.
            dot_color = mark_color
            if working:
                card.halo = self.create_image(dot_x, dot_y)
        else:
            dot_color = theme.SUCCESS if connected else theme.BORDER_STRONG
            if connected:
                halo = px(_HALO)
                self.create_image(dot_x, dot_y, image=theme.shape_image(
                    self, halo, halo, halo / 2, theme.SUCCESS, alpha=0.20))
        card.ring = self.create_image(dot_x, dot_y, image=theme.shape_image(
            self, ring, ring, ring / 2, state.fill))
        self.create_image(dot_x, dot_y, image=theme.shape_image(
            self, dot, dot, dot / 2, dot_color))

        # Hosts left out of bulk actions recede, so the fleet you are acting on
        # reads at a glance.
        card.name = self.create_text(
            text_x, name_y, anchor="w", font=theme.tk_font(self, "body_strong"),
            fill=theme.TEXT if host.include_in_bulk else theme.TEXT_3,
            text=self._ellipsize(host.display_name, "body_strong", card.name_limit),
        )
        caption = theme.tk_font(self, "caption")
        limit = right - px(12) - text_x
        y = top + px(_PAD) + name_h + row_h // 2
        for text, color in ((host.address, theme.TEXT_3), (host.os_pretty, theme.TEXT_3)):
            if text:
                self.create_text(text_x, y, anchor="w", font=caption, fill=color,
                                 text=self._ellipsize(text, "caption", limit))
                y += row_h
        if update_text:
            self.create_text(text_x, y + px(2), anchor="w", font=caption, fill=update_color,
                             text=self._ellipsize(update_text, "caption", limit))

        # Trailing edge: the bulk-update switch, always visible, with edit and
        # remove appearing beside it on hover.
        switch_y = name_y - px(_SWITCH_H) // 2
        card.track = self.create_image(switch_x, switch_y, anchor="nw")
        card.knob = self.create_image(
            0, switch_y + (px(_SWITCH_H) - px(_KNOB)) // 2, anchor="nw",
            image=theme.shape_image(self, px(_KNOB), px(_KNOB), px(_KNOB) / 2, theme.TEXT),
        )
        slop = px(5)
        card.boxes["switch"] = (switch_x - slop, switch_y - slop,
                                switch_x + px(_SWITCH_W) + slop, switch_y + px(_SWITCH_H) + slop)
        target = 1.0 if host.include_in_bulk else 0.0
        if state.knob_target != target:
            self._slide_switch(host, state, target)
        self._place_switch(card)

        tool_y = name_y - tool // 2
        glyphs = theme.icon_font(self, 12)
        for part, x, glyph, hover in (("edit", edit_x, theme.icon("edit"), theme.SURFACE_3),
                                      ("remove", remove_x, theme.icon("close"), _REMOVE_HOVER)):
            backdrop = self.create_image(
                x, tool_y, anchor="nw", state="hidden",
                image=theme.shape_image(self, tool, tool, px(7), hover),
            )
            item = self.create_text(x + tool // 2, name_y, text=glyph, font=glyphs,
                                    fill=theme.TEXT_2, state="hidden")
            card.tools[part] = (backdrop, item)
            card.boxes[part] = (x, tool_y, x + tool, tool_y + tool)
        return card

    def _draw_header(self, group: Group, count: int, top: int, width: int) -> _Header:
        """A group's header: chevron, its icon, its name, and how many hosts it
        holds. The icon sits over the hosts' icons below and the name over their
        names, so a group reads as the head of its own column."""
        px = self._px
        right = width - px(_GUTTER)
        height = px(_HEADER)
        middle = top + height // 2
        header = _Header(group=group, top=top, bottom=top + height, right=right)
        header.background = self.create_image(
            0, top, anchor="nw", state="hidden",
            image=theme.shape_image(self, right, height, px(7), _HOVER),
        )
        self.create_text(
            px(8), middle, font=theme.icon_font(self, 7), fill=theme.TEXT_3,
            text=theme.icon("collapsed" if group.collapsed else "expanded"),
        )
        self.create_text(
            px(13) + px(_TILE) // 2, middle, font=theme.icon_font(self, 11),
            fill=group.color or theme.TEXT_3, text=theme.group_icon(group.icon),
        )
        caption = theme.tk_font(self, "caption")
        label = str(count)
        if group.color:
            # The count on a wash of the group's colour.
            pill_w = max(px(22), caption.measure(label) + px(12))
            pill_h = px(16)
            left = right - px(8) - pill_w
            self.create_image(left, middle - pill_h // 2, anchor="nw", image=theme.shape_image(
                self, pill_w, pill_h, pill_h / 2, group.color, alpha=0.16))
            self.create_text(left + pill_w // 2, middle, font=caption, fill=group.color,
                             text=label)
        else:
            left = right - px(12) - caption.measure(label)
            self.create_text(right - px(12), middle, anchor="e", font=caption,
                             fill=theme.TEXT_3, text=label)
        text_x = px(_CARD_TEXT_X)
        self.create_text(
            text_x, middle, anchor="w", font=theme.tk_font(self, "small_strong"),
            fill=theme.TEXT_2,
            text=self._ellipsize(group.name, "small_strong", left - px(8) - text_x),
        )
        return header

    def _draw_group_hint(self, top: int) -> int:
        """What an open group with no hosts shows. Returns its bottom edge."""
        height = self._px(theme.line_height("caption")) + self._px(6)
        self.create_text(self._px(_CARD_TEXT_X), top + height // 2, anchor="w",
                         font=theme.tk_font(self, "caption"), fill=theme.TEXT_3,
                         text="Drag a host here")
        return top + height + self._px(_GAP)

    def _draw_empty_hint(self, width: int) -> int:
        """What the sidebar shows before any host exists. Returns its bottom edge."""
        px = self._px
        font = theme.tk_font(self, "small")
        lines = ("No hosts yet.", "Add one, or import the hosts", "from your SSH config.")
        line_h = px(theme.line_height("small"))
        top, right = px(8), width - px(_GUTTER)
        height = 2 * px(14) + line_h * len(lines)
        self.create_image(0, top, anchor="nw", image=theme.shape_image(
            self, right, height, px(_RADIUS), theme.BORDER, outline=max(1, px(1))))
        for index, line in enumerate(lines):
            self.create_text(px(14), top + px(14) + line_h * index + line_h // 2,
                             anchor="w", text=line, font=font, fill=theme.TEXT_3)
        return top + height

    def _ellipsize(self, text: str, role: str, limit: int) -> str:
        """``text`` cut to fit ``limit`` pixels, ending in an ellipsis if it had to be."""
        key = (text, role, limit, self._scale)
        cached = self._ellipsis_cache.get(key)
        if cached is not None:
            return cached
        fitted = theme.fit_text(text, limit, theme.tk_font(self, role).measure)
        if len(self._ellipsis_cache) > 2000:
            self._ellipsis_cache.clear()
        self._ellipsis_cache[key] = fitted
        return fitted

    def _pulse(self, reschedule: bool = True) -> None:
        """Breathe the halo of every host still working, all in step."""
        if reschedule:
            self._pulse_job = None
        working = [card for card in self._cards if card.halo]
        if not working:
            return
        phase = (time.perf_counter() * 1000 % _PULSE_MS) / _PULSE_MS
        level = round((0.5 - 0.5 * math.cos(phase * 2 * math.pi)) * _PULSE_STEPS)
        size = self._px(_HALO)
        try:
            for card in working:
                color = self._marks[id(card.host)][0]
                self.itemconfigure(card.halo, image=theme.shape_image(
                    self, size, size, size / 2, color,
                    alpha=0.10 + 0.32 * level / _PULSE_STEPS))
            if reschedule:
                self._pulse_job = self.after(_PULSE_MS // (2 * _PULSE_STEPS), self._pulse)
        except tk.TclError:
            pass

    def _place_switch(self, card: _Card) -> None:
        """Put the knob and track colour where ``card.state.knob`` (0–1) says."""
        px = self._px
        position = card.state.knob
        step = round(position * _SWITCH_STEPS)
        color = theme.blend(theme.SURFACE_3, theme.ACCENT, step / _SWITCH_STEPS)
        self.itemconfigure(card.track, image=theme.shape_image(
            self, px(_SWITCH_W), px(_SWITCH_H), px(_SWITCH_H) / 2, color))
        inset = (px(_SWITCH_H) - px(_KNOB)) // 2
        travel = px(_SWITCH_W) - px(_KNOB) - 2 * inset
        y = self.coords(card.knob)[1]
        self.coords(card.knob, card.track_x + inset + round(travel * position), y)

    def _slide_switch(self, host: Host, state: _CardState, target: float) -> None:
        start = state.knob
        state.knob_target = target

        def apply(progress: float) -> None:
            state.knob = start + (target - start) * progress
            card = self._by_host.get(id(host))
            if card is not None:
                self._place_switch(card)

        self._animate(("knob", id(host)), 140, apply)

    # ── Hover ───────────────────────────────────────────────────────────────

    def _locate(self, x: int, y: int) -> tuple[Optional[_Card], str]:
        """The card under a window point, and which part of it: ``body``,
        ``switch``, ``edit`` or ``remove`` — or ``thumb`` for the scrollbar strip."""
        if self._max_offset() > 0 and x >= self.winfo_width() - self._px(_GUTTER):
            return None, "thumb"
        cy = y + self._origin
        index = bisect_right(self._tops, cy) - 1
        if index < 0:
            return None, ""
        card = self._cards[index]
        if cy >= card.bottom or x >= card.right:
            return None, ""
        for part, (x0, y0, x1, y1) in card.boxes.items():
            if x0 <= x < x1 and y0 <= cy < y1:
                return card, part
        return card, "body"

    def _header_at(self, x: int, y: int) -> Optional[_Header]:
        """The group header under a window point, if any."""
        cy = y + self._origin
        for header in self._headers:
            if header.top <= cy < header.bottom and x < header.right:
                return header
        return None

    def _update_hover(self) -> None:
        """Bring hover state in line with where the pointer is over the content.

        Called on pointer motion and also after every scroll step and redraw:
        the content moves under a still pointer just as often as the reverse.
        """
        self._update_card_hover()
        idle = not self._dragging and self._reorder is None and self._pointer is not None
        header = self._header_at(*self._pointer) if idle else None
        if header is self._hover_header:
            return
        if self._hover_header is not None:
            self.itemconfigure(self._hover_header.background, state="hidden")
        self._hover_header = header
        if header is not None:
            self.itemconfigure(header.background, state="normal")
            self.configure(cursor="hand2")
        elif self._hover[1] not in _TIPS and self._reorder is None:
            self.configure(cursor="")

    def _update_card_hover(self) -> None:
        if self._dragging:
            card, part = None, "thumb"
        elif self._pointer is None or self._reorder is not None:
            card, part = None, ""
        else:
            card, part = self._locate(*self._pointer)
        old_card, old_part = self._hover
        if card is old_card and part == old_part:
            return
        self._hover = (card, part)
        self._tip.hide()

        if old_card is not card:
            if old_card is not None:
                self._paint_card(old_card, hovered=False)
            if card is not None:
                self._paint_card(card, hovered=True)
        if old_card is not None and old_part in old_card.tools:
            self._paint_tool(old_card, old_part, hovered=False)
        if card is not None and part in card.tools:
            self._paint_tool(card, part, hovered=True)

        if self._reorder is None:
            self.configure(cursor="hand2" if part in _TIPS else "")
        if card is not None and part in _TIPS:
            box = card.boxes[part]
            self._tip.schedule(_TIPS[part], lambda: (
                self.winfo_rootx() + box[0],
                self.winfo_rooty() + box[3] - self._origin + self._px(6),
            ))
        self._wake_thumb()

    def _paint_card(self, card: _Card, *, hovered: bool) -> None:
        host = card.host
        if host is self._active:
            target = theme.SURFACE_2
        else:
            target = _HOVER if hovered else theme.SIDEBAR
        self._ease_fill(host, target)
        for _backdrop, glyph in card.tools.values():
            self.itemconfigure(glyph, state="normal" if hovered else "hidden")
        limit = card.name_limit_hovered if hovered else card.name_limit
        self.itemconfigure(card.name, text=self._ellipsize(host.display_name, "body_strong", limit))

    def _paint_tool(self, card: _Card, part: str, *, hovered: bool) -> None:
        backdrop, glyph = card.tools[part]
        self.itemconfigure(backdrop, state="normal" if hovered else "hidden")
        lit = theme.DANGER if part == "remove" else theme.TEXT
        self.itemconfigure(glyph, fill=lit if hovered else theme.TEXT_2)

    def _ease_fill(self, host: Host, target: str) -> None:
        state = self._states.get(id(host))
        if state is None:
            return
        key = ("fill", id(host))
        self._animations.pop(key, None)
        start = state.fill
        if start == target:
            return

        def apply(progress: float) -> None:
            state.fill = theme.blend(start, target, progress)
            card = self._by_host.get(id(host))
            if card is not None:
                self.itemconfigure(card.background, fill=state.fill)
                ring = self._px(_DOT) + 2 * self._px(2)
                self.itemconfigure(card.ring, image=theme.shape_image(
                    self, ring, ring, ring / 2, state.fill))

        self._animate(key, 100, apply)

    # ── Pointer events ──────────────────────────────────────────────────────

    def _on_motion(self, event) -> None:
        self._pointer = (event.x, event.y)
        if self._dragging:
            self._drag_to(event.y)
        elif self._reorder is not None:
            self._reorder_to()
        elif self._press is not None and self._may_reorder(self._press[0]) and max(
                abs(event.x - self._press[2]), abs(event.y - self._press[3])) > self._px(_DRAG_SLOP):
            self._start_reorder()
        else:
            self._update_hover()

    def _on_leave(self, _event) -> None:
        if self._reorder is not None:
            return  # The pointer is grabbed while a button is down; keep tracking.
        self._pointer = None
        self._update_hover()

    def _on_press(self, event, double: bool = False) -> None:
        self._tip.hide()
        self._pointer = (event.x, event.y)
        self._pressed = self._press = None
        self._finish_reorder(commit=False)
        if time.perf_counter() - self._reorder_ended < 0.6:
            double = False  # A press right after a drag is not half a double-click.
        card, part = self._locate(event.x, event.y)
        header = self._header_at(event.x, event.y)
        if part == "thumb":
            self._start_drag(event.y)
        elif header is not None:
            self._press = ("group", header.group.name, event.x, event.y)
        elif card is None:
            return
        elif part == "body":
            host = card.host
            if double and self._on_activate is not None:
                # The callbacks redraw the list, so nothing here may touch
                # ``card`` afterwards.
                self._on_activate(host)
            else:
                # A card is selected on release, not on press: the press may be
                # the start of a drag, and selecting a host drops the session
                # with the one before it.
                self._press = ("host", host, event.x, event.y)
        else:
            # Controls act on release, so a press can be dragged off to cancel.
            self._pressed = (card.host, part)

    def _on_release(self, event) -> None:
        if self._dragging:
            self._dragging = False
            self._update_hover()
            self._wake_thumb()
            return
        if self._reorder is not None:
            self._pointer = (event.x, event.y)
            self._reorder_to()
            self._finish_reorder(commit=True)
            return
        press, self._press = self._press, None
        if press is not None:
            kind, what = press[0], press[1]
            if kind == "host":
                card, part = self._locate(event.x, event.y)
                if card is not None and card.host is what and part == "body":
                    self._on_select(what)
            else:
                header = self._header_at(event.x, event.y)
                if header is not None and header.group.name == what:
                    self._toggle_group(header.group)
            return
        pressed, self._pressed = self._pressed, None
        if pressed is None:
            return
        card, part = self._locate(event.x, event.y)
        if card is None or card.host is not pressed[0] or part != pressed[1]:
            return
        host = card.host
        if part == "switch":
            self._toggle(host)
        elif part == "edit":
            self._on_edit(host)
        elif part == "remove":
            self._on_remove(host)

    def _toggle(self, host: Host) -> None:
        host.include_in_bulk = not host.include_in_bulk
        self._redraw()
        if self._on_toggle is not None:
            self._on_toggle(host)

    def _toggle_group(self, group: Group) -> None:
        group.collapsed = not group.collapsed
        self._redraw()
        self._group_action("toggled", group.name)

    def _group_action(self, action: str, name: str = "", host: Optional[Host] = None) -> None:
        if self._on_group is not None:
            self._on_group(action, name, host)

    def _on_menu(self, event) -> None:
        if self._reorder is not None:
            return
        card, _part = self._locate(event.x, event.y)
        header = self._header_at(event.x, event.y)
        if header is not None:
            items = self._group_menu(header.group)
        elif card is not None:
            items = self._host_menu(card.host)
        elif self._on_group is not None:
            items = [("New group…", lambda: self._group_action("new"))]
        else:
            return
        self._tip.hide()
        if self._menu is not None:
            self._menu.destroy()
        self._menu = _context_menu(self, items)
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _host_menu(self, host: Host) -> list:
        fleet = "Skip in fleet-wide updates" if host.include_in_bulk else "Include in fleet-wide updates"
        items: list = [("Select", lambda: self._on_select(host))]
        if self._on_activate is not None and host is not self._connected:
            items.append(("Connect", lambda: self._on_activate(host)))
        items += [("Edit…", lambda: self._on_edit(host)), (fleet, lambda: self._toggle(host))]
        if self._on_move_host is not None and self._on_group is not None:
            # The same moves as dragging, for anyone who would rather not drag.
            places: list = []
            if host.group:
                places.append(("No group", lambda: self._on_move_host(host, "", None)))
            places += [
                (group.name, lambda name=group.name: self._on_move_host(host, name, None))
                for group in self._groups if group.name != host.group
            ]
            if places:
                places.append(None)
            places.append(("New group…", lambda: self._group_action("new", "", host)))
            items.append(("Move to group", places))
        return items + [None, ("Remove…", lambda: self._on_remove(host))]

    def _group_menu(self, group: Group) -> list:
        name = group.name
        items: list = [("Expand" if group.collapsed else "Collapse",
                        lambda: self._toggle_group(group))]
        if self._on_group is not None:
            items += [
                ("Edit group…", lambda: self._group_action("edit", name)),
                None,
                ("New group…", lambda: self._group_action("new")),
                None,
                ("Delete group…", lambda: self._group_action("delete", name)),
            ]
        return items

    # ── Dragging to reorder ─────────────────────────────────────────────────
    # A press on a card or a header that travels becomes a drag. While it lasts
    # a marker shows where the thing would land — a line between rows, or a
    # wash over the group it would join — and a label follows the pointer.

    def _may_reorder(self, kind: str) -> bool:
        if self._marks:
            return False  # Mid bulk run the order is in use; leave it alone.
        if kind == "host":
            return self._on_move_host is not None and (len(self._hosts) > 1 or bool(self._groups))
        return self._on_move_group is not None and len(self._groups) > 1

    def _start_reorder(self) -> None:
        kind, what = self._press[0], self._press[1]
        self._press = None
        self._reorder = (kind, what)
        self._tip.hide()
        self._scroll_job_cancel()
        self.configure(cursor="fleur")
        self.focus_set()  # So Escape reaches us.
        self._update_hover()
        self._reorder_to()

    def _reorder_to(self) -> None:
        """Work out and show where a drop at the pointer would land."""
        if self._reorder is None or self._pointer is None:
            return
        x, y = self._pointer
        view = self.winfo_height()
        cy = min(max(y, 0), max(view - 1, 0)) + self._origin
        kind, what = self._reorder
        self._drop = (self._host_drop(cy) if kind == "host" else self._group_drop(cy))
        self._draw_drop(x, cy, what.display_name if kind == "host" else str(what))

        edge = self._px(_EDGE)
        pull = (y - edge if y < edge else y - (view - edge) if y > view - edge else 0)
        if pull and self._max_offset() > 0 and self._edge_job is None:
            self._edge_job = self.after(16, self._edge_scroll)

    def _edge_scroll(self) -> None:
        """Scroll while a drag is held near an end; faster the nearer the end."""
        self._edge_job = None
        if self._reorder is None or self._pointer is None:
            return
        y, view, edge = self._pointer[1], self.winfo_height(), self._px(_EDGE)
        pull = (y - edge if y < edge else y - (view - edge) if y > view - edge else 0)
        if not pull:
            return
        step = max(-edge, min(edge, pull)) / edge * self._px(14)
        before = self._offset
        try:
            self._scroll_to(self._offset + step, animate=False)
            if self._offset != before:
                self._reorder_to()
        except tk.TclError:
            pass

    def _host_drop(self, cy: int) -> tuple:
        """Where a host dropped at canvas ``cy`` lands: ``("host", group name,
        the host it goes ahead of or None, marker)`` — the marker being the
        ``y`` of the line to draw, or the header of the group it would join."""
        gap = self._px(_GAP)
        loose = self._sections[0]
        for index, section in enumerate(self._sections):
            # A section runs to the top of the next one's header, so the space
            # under its last card still means "the end of this section".
            following = self._sections[index + 1:index + 2]
            if following and cy >= following[0].header.top:
                continue
            header = section.header
            if header is not None and index == 1 and not loose.cards and (
                    cy < header.top + (header.bottom - header.top) // 2):
                # Nothing is ungrouped, so there is no row to aim at: the top
                # of the first header is the way out of every group.
                return "host", "", None, max(header.top - gap // 2, 1)
            if header is not None and (cy < header.bottom or not section.cards):
                return "host", section.name, None, header
            for card in section.cards:
                if cy < (card.top + card.bottom) // 2:
                    return "host", section.name, card.host, max(card.top - gap // 2, 1)
            if section.cards:
                return "host", section.name, None, section.cards[-1].bottom + gap // 2
            return "host", section.name, None, 1  # No hosts and no groups at all.
        return "host", "", None, 1

    def _group_drop(self, cy: int) -> tuple:
        """Where a group dropped at canvas ``cy`` lands: ``("group", the group
        it goes ahead of or None for last, y of the line to draw)``."""
        lift = self._px(_HEADER_GAP) // 2
        for section in self._sections[1:]:
            top = section.header.top
            if cy < (top + section.bottom) // 2:
                return "group", section.name, max(top - lift, 1)
        return "group", None, self._content - self._px(_GAP) // 2

    def _draw_drop(self, x: int, cy: int, label: str) -> None:
        self.delete("drop")
        px = self._px
        marker = self._drop[-1] if self._drop else None
        right = self.winfo_width() - px(_GUTTER)
        if isinstance(marker, _Header):
            self.create_image(0, marker.top, anchor="nw", tags="drop", image=theme.shape_image(
                self, marker.right, marker.bottom - marker.top, px(7), theme.ACCENT, alpha=0.28))
        elif marker is not None:
            self.create_line(px(8), marker, right - px(8), marker, tags="drop",
                             fill=theme.ACCENT, width=max(2, px(2)), capstyle="round")
        # The label rides just below and beside the pointer, clear of the marker.
        font = theme.tk_font(self, "small_strong")
        text = self._ellipsize(label, "small_strong", px(150))
        width, height = font.measure(text) + px(20), px(26)
        left = max(0, min(x + px(12), right - width))
        top = cy + px(12)
        if top + height > self._origin + self.winfo_height():
            top = cy - px(10) - height  # No room below: ride above instead.
        self.create_image(left, top, anchor="nw", tags="drop",
                          image=theme.shape_image(self, width, height, px(8), _GHOST))
        self.create_text(left + px(10), top + height // 2, anchor="w", tags="drop",
                         font=font, fill=theme.TEXT, text=text)

    def _finish_reorder(self, *, commit: bool) -> None:
        """End a drag, moving what was dragged if ``commit`` and it has a target."""
        if self._reorder is None:
            return
        (kind, what), drop = self._reorder, self._drop
        self._reorder = self._drop = None
        self._reorder_ended = time.perf_counter()
        if self._edge_job is not None:
            self.after_cancel(self._edge_job)
            self._edge_job = None
        self.delete("drop")
        self.configure(cursor="")
        self._update_hover()
        if not commit or drop is None:
            return
        # The callbacks redraw the list.
        if kind == "host":
            self._on_move_host(what, drop[1], drop[2])
        else:
            self._on_move_group(what, drop[1])

    # ── Scrolling ───────────────────────────────────────────────────────────

    def _on_configure(self, _event) -> None:
        if (self.winfo_width(), theme.widget_scale(self)) != self._drawn_for:
            self._redraw()
        else:
            self._fit_scroll()
        if self._reveal_pending:
            self._reveal_active()

    def _on_wheel(self, event) -> str:
        self._scroll_to(self._target - event.delta / 120 * self._px(_WHEEL_PX))
        return "break"

    def _max_offset(self) -> int:
        return max(0, self._content - self.winfo_height())

    def _fit_scroll(self) -> None:
        """Re-clamp the scroll position after the content or the view changed size."""
        region = max(self._content, self.winfo_height(), 1)
        self.configure(scrollregion=(0, 0, max(self.winfo_width(), 1), region))
        limit = self._max_offset()
        self._target = min(self._target, limit)
        self._offset = min(self._offset, limit)
        self._show_offset(wake=False)

    def _scroll_to(self, target: float, *, animate: bool = True) -> None:
        self._target = max(0.0, min(float(target), float(self._max_offset())))
        if not animate:
            self._offset = self._target
            self._show_offset()
        elif self._scroll_job is None and self._offset != self._target:
            self._scroll_clock = time.perf_counter()
            self._scroll_step()

    def _scroll_step(self) -> None:
        """One frame of a glide: close a time-based share of the remaining distance."""
        self._scroll_job = None
        now = time.perf_counter()
        elapsed, self._scroll_clock = max(now - self._scroll_clock, 0.008), now
        remaining = self._target - self._offset
        if abs(remaining) < 0.5:
            self._offset = self._target
        else:
            self._offset += remaining * (1 - math.exp(-elapsed / _SCROLL_TAU))
        try:
            self._show_offset()
            if self._offset != self._target:
                self._scroll_job = self.after(_FRAME_MS, self._scroll_step)
        except tk.TclError:
            pass

    def _show_offset(self, *, wake: bool = True) -> None:
        region = max(self._content, self.winfo_height(), 1)
        self._origin = round(self._offset)
        self.yview_moveto(self._origin / region)
        self._place_fades()
        self._place_thumb()
        self._update_hover()
        if wake:
            self._wake_thumb()

    def _place_fades(self) -> None:
        """Soften the top and bottom edges wherever cards continue beyond them.

        Each fade deepens over the first few pixels of scrolling rather than
        switching on, so the list never visibly gains or loses an edge.
        """
        top, bottom = self._fades
        if not top:
            return
        width = max(1, self.winfo_width() - self._px(_GUTTER))
        depth = self._px(_FADE)
        hidden_above = self._origin
        hidden_below = self._max_offset() - self._origin
        for item, hidden, y, downward in (
            (top, hidden_above, self._origin, True),
            (bottom, hidden_below, self._origin + self.winfo_height(), False),
        ):
            if hidden <= 0:
                self.itemconfigure(item, state="hidden")
                continue
            image = theme.fade_image(self, width, min(depth, hidden), theme.SIDEBAR,
                                     downward=downward)
            self.itemconfigure(item, image=image, state="normal")
            self.coords(item, 0, y)
            self.tag_raise(item)

    def _reveal_active(self) -> None:
        """Scroll just far enough that the selected card is fully in view."""
        if self._active is None:
            self._reveal_pending = False
            return
        card = self._by_host.get(id(self._active))
        view = self.winfo_height()
        if card is None or view <= 1:
            return  # Not drawn yet; <Configure> tries again.
        self._reveal_pending = False
        margin = self._px(_GAP)
        if card.top - margin < self._target:
            self._scroll_to(card.top - margin)
        elif card.bottom + margin > self._target + view:
            self._scroll_to(card.bottom + margin - view)

    # ── Scrollbar ───────────────────────────────────────────────────────────
    # An overlay thumb in the gutter beside the cards: invisible until the
    # pointer is over the list or the list is moving, then faded back out.

    def _thumb_span(self) -> tuple[float, float]:
        """The thumb's top and length within the view, in pixels."""
        view = self.winfo_height()
        margin = self._px(3)
        track = max(1, view - 2 * margin)
        length = min(track, max(self._px(_THUMB_MIN), round(track * view / max(self._content, 1))))
        limit = self._max_offset()
        top = margin + (track - length) * (self._offset / limit if limit else 0.0)
        return top, length

    def _place_thumb(self) -> None:
        if not self._thumb:
            return
        if self._max_offset() <= 0:
            self.itemconfigure(self._thumb, state="hidden")
            return
        top, length = self._thumb_span()
        x = self.winfo_width() - self._px(_GUTTER) / 2
        cap = self._px(_THUMB) / 2  # Round caps extend past the line's ends.
        self.coords(self._thumb, x, self._origin + top + cap,
                    x, self._origin + top + length - cap)
        self.itemconfigure(self._thumb, state="normal")
        self.tag_raise(self._thumb)

    def _wake_thumb(self) -> None:
        if self._thumb_job is not None:
            self.after_cancel(self._thumb_job)
            self._thumb_job = None
        if self._max_offset() <= 0:
            return
        grabbed = self._dragging or self._hover[1] == "thumb"
        self._fade_thumb(theme.TEXT_3 if grabbed else theme.BORDER_STRONG)
        if self._pointer is None and not self._dragging:
            self._thumb_job = self.after(900, self._rest_thumb)

    def _rest_thumb(self) -> None:
        self._thumb_job = None
        self._fade_thumb(theme.SIDEBAR, duration=260)

    def _fade_thumb(self, target: str, duration: int = 120) -> None:
        key = ("thumb",)
        self._animations.pop(key, None)
        start = self._thumb_color
        if start == target:
            return

        def apply(progress: float) -> None:
            self._thumb_color = theme.blend(start, target, progress)
            if self._thumb:
                self.itemconfigure(self._thumb, fill=self._thumb_color)

        self._animate(key, duration, apply)

    def _start_drag(self, y: int) -> None:
        top, length = self._thumb_span()
        on_thumb = top <= y <= top + length
        # A click on the bare track brings the thumb's middle to the pointer.
        self._drag_grab = y - top if on_thumb else length / 2
        self._dragging = True
        self._scroll_job_cancel()
        if not on_thumb:
            self._drag_to(y)
        self._update_hover()

    def _drag_to(self, y: int) -> None:
        _top, length = self._thumb_span()
        margin = self._px(3)
        travel = self.winfo_height() - 2 * margin - length
        if travel <= 0:
            return
        fraction = (y - self._drag_grab - margin) / travel
        self._scroll_to(fraction * self._max_offset(), animate=False)

    def _scroll_job_cancel(self) -> None:
        if self._scroll_job is not None:
            self.after_cancel(self._scroll_job)
            self._scroll_job = None
        self._target = self._offset

    # ── Animation ───────────────────────────────────────────────────────────
    # One timer drives every running animation — hover fills, switch slides,
    # the scrollbar fade — so they land in the same frame.

    def _animate(self, key: tuple, duration: int, apply: Callable[[float], None]) -> None:
        """Call ``apply`` with an eased 0–1 over ``duration`` ms. A new animation
        under the same ``key`` replaces the one running."""
        self._animations[key] = (time.perf_counter(), duration / 1000, apply)
        if self._animation_job is None:
            self._animation_job = self.after(_FRAME_MS, self._animation_frame)

    def _animation_frame(self) -> None:
        self._animation_job = None
        now = time.perf_counter()
        try:
            for key, (started, duration, apply) in list(self._animations.items()):
                t = min(1.0, (now - started) / duration)
                if t >= 1.0:
                    del self._animations[key]
                apply(1 - (1 - t) ** 3)
            if self._animations:
                self._animation_job = self.after(_FRAME_MS, self._animation_frame)
        except tk.TclError:
            self._animations.clear()

    def destroy(self) -> None:
        self._tip.hide()
        for job in (self._animation_job, self._scroll_job, self._thumb_job, self._pulse_job,
                    self._edge_job):
            if job is not None:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
        self._animation_job = self._scroll_job = self._thumb_job = self._pulse_job = None
        self._edge_job = None
        self._animations.clear()
        super().destroy()


def _context_menu(parent, items) -> tk.Menu:
    menu = tk.Menu(
        parent, tearoff=0, bg=theme.SURFACE_2, fg=theme.TEXT,
        activebackground=theme.ACCENT, activeforeground="#FFFFFF",
        bd=0, relief="flat", font=(theme.UI_FAMILY, 10),
    )
    for item in items:
        if item is None:
            menu.add_separator()
        elif isinstance(item[1], list):
            menu.add_cascade(label=item[0], menu=_context_menu(menu, item[1]))
        else:
            label, command = item
            menu.add_command(label=label, command=command)
    return menu


def _update_summary(host: Host) -> tuple[str, str]:
    """Return the ``(text, colour)`` describing this host's update state."""
    count = host.pending_updates
    if count == UPDATES_UNKNOWN:
        return "", theme.TEXT_3
    if count == UPDATES_FAILED:
        return "⚠  update check failed", theme.DANGER
    if count == 0:
        return "✓  up to date", theme.SUCCESS
    plural = "" if count == 1 else "s"
    return f"↑  {count} update{plural} available", theme.ORANGE


def os_badge_color(host: Optional[Host]) -> str:
    """Badge colour for the header bar's OS chip."""
    if host is None:
        return distro.DEFAULT_BRAND_COLOR
    return distro.brand_color(host.os_info, host.os_like)
