"""The sidebar host list, driven as a real widget.

Everything in the list — cards, switches, the scrollbar — is drawn on one canvas
and hit-tested by hand, so the only honest test is to build it and poke it.
These need a display; without one (a headless Linux box, say) they are skipped.
The window is parked off-screen and nothing here touches the network or the
user's configuration.
"""

import time
import tkinter as tk
import unittest
from types import SimpleNamespace

from gui import theme
from gui.host_list import HostList
from models.groups import Group
from models.host import Host

_root = None


def setUpModule():
    global _root
    try:
        import customtkinter as ctk

        _root = ctk.CTk()
    except tk.TclError as exc:  # No display to draw on.
        raise unittest.SkipTest(f"no display: {exc}")
    # Fonts are cached per interpreter; another module's window may have made
    # them, and that window is gone.
    theme._font_cache.clear()
    theme._tk_font_cache.clear()
    _root.geometry("280x360-4000-4000")
    _root.update()


def tearDownModule():
    if _root is not None:
        _root.destroy()


def _settle(seconds: float = 0.3) -> None:
    """Let timers and animations run for ``seconds``."""
    deadline = time.perf_counter() + seconds
    while time.perf_counter() < deadline:
        _root.update()
        time.sleep(0.005)


def _hosts(count: int) -> list[Host]:
    return [
        Host(hostname=f"192.0.2.{index + 1}", username="deploy", label=f"host-{index:02d}",
             os_info="debian", os_pretty="Debian GNU/Linux 12 (bookworm)")
        for index in range(count)
    ]


def _at(x: int, y: int, **extra) -> SimpleNamespace:
    return SimpleNamespace(x=x, y=y, x_root=x, y_root=y, **extra)


class HostListCase(unittest.TestCase):
    COUNT = 3
    HEIGHT = 360
    GROUPS: tuple[str, ...] = ()
    """Group names; host ``i`` is filed under ``FILED[i]`` when that is set."""
    FILED: tuple[str, ...] = ()

    def setUp(self):
        _root.geometry(f"280x{self.HEIGHT}-4000-4000")
        self.calls: list[tuple] = []

        def record(kind):
            return lambda host: self.calls.append((kind, host))

        self.list = HostList(
            _root,
            on_select=record("select"),
            on_edit=record("edit"),
            on_remove=record("remove"),
            on_toggle=record("toggle"),
            on_activate=record("activate"),
            on_move_host=lambda *move: self.calls.append(("move", *move)),
            on_move_group=lambda *move: self.calls.append(("move group", *move)),
            on_group=lambda *action: self.calls.append(("group", *action)),
        )
        self.list.pack(fill="both", expand=True)
        self.hosts = _hosts(self.COUNT)
        for host, name in zip(self.hosts, self.FILED):
            host.group = name
        self.groups = [Group(name) for name in self.GROUPS]
        self.list.set_hosts(self.hosts, self.groups)
        _root.update()

    def tearDown(self):
        self.list.destroy()
        _root.update()

    def card(self, index: int):
        return self.list._cards[index]

    def middle(self, index: int, part: str = "body") -> tuple[int, int]:
        """A window point inside one part of a card."""
        card = self.card(index)
        if part == "body":
            x, y = self.list._px(60), (card.top + card.bottom) // 2
        else:
            x0, y0, x1, y1 = card.boxes[part]
            x, y = (x0 + x1) // 2, (y0 + y1) // 2
        return x, y - self.list._origin

    def click(self, index: int, part: str) -> None:
        point = _at(*self.middle(index, part))
        self.list._on_press(point)
        self.list._on_release(point)

    def header(self, name: str):
        return next(h for h in self.list._headers if h.group.name == name)

    def on_header(self, name: str) -> tuple[int, int]:
        """A window point in the middle of a group's header."""
        header = self.header(name)
        return self.list._px(60), (header.top + header.bottom) // 2 - self.list._origin

    def drag(self, start: tuple[int, int], end: tuple[int, int]) -> None:
        self.list._on_press(_at(*start))
        self.list._on_motion(_at(start[0], start[1] + self.list._px(10)))
        self.list._on_motion(_at(*end))
        self.list._on_release(_at(*end))


class TestDrawing(HostListCase):
    def test_one_card_per_host_in_order(self):
        self.assertEqual([card.host for card in self.list._cards], self.hosts)
        tops = [card.top for card in self.list._cards]
        self.assertEqual(tops, sorted(tops))

    def test_an_empty_list_explains_itself(self):
        self.list.set_hosts([])
        self.assertEqual(self.list._cards, [])
        texts = [self.list.itemcget(item, "text") for item in self.list.find_all()
                 if self.list.type(item) == "text"]
        self.assertTrue(any(texts))

    def test_a_long_name_is_cut_with_an_ellipsis(self):
        self.hosts[0].label = "nas-archive-with-a-very-long-descriptive-label"
        self.list.refresh()
        shown = self.list.itemcget(self.card(0).name, "text")
        self.assertTrue(shown.endswith("…"))
        self.assertLess(len(shown), len(self.hosts[0].label))

    def test_redrawing_keeps_card_state(self):
        state = self.list._states[id(self.hosts[0])]
        self.list.refresh()
        self.assertIs(self.list._states[id(self.hosts[0])], state)

    def test_removed_hosts_lose_their_state(self):
        gone = self.hosts[0]
        self.list.set_hosts(self.hosts[1:])
        self.assertNotIn(id(gone), self.list._states)


class TestPointer(HostListCase):
    def test_parts_of_a_card_are_told_apart(self):
        for part in ("body", "switch", "edit", "remove"):
            with self.subTest(part):
                card, found = self.list._locate(*self.middle(1, part))
                self.assertIs(card.host, self.hosts[1])
                self.assertEqual(found, part)

    def test_below_the_last_card_is_nothing(self):
        self.assertEqual(self.list._locate(40, self.card(-1).bottom + 5), (None, ""))

    def test_clicking_a_card_selects_it(self):
        # On release: the press might have been the start of a drag.
        self.list._on_press(_at(*self.middle(2)))
        self.assertEqual(self.calls, [])
        self.list._on_release(_at(*self.middle(2)))
        self.assertEqual(self.calls, [("select", self.hosts[2])])

    def test_releasing_on_another_card_selects_nothing(self):
        self.list._on_press(_at(*self.middle(2)))
        self.list._on_release(_at(*self.middle(0)))
        self.assertEqual(self.calls, [])

    def test_double_clicking_a_card_activates_it(self):
        self.list._on_press(_at(*self.middle(2)), double=True)
        self.assertEqual(self.calls, [("activate", self.hosts[2])])

    def test_the_switch_toggles_fleet_membership(self):
        self.assertTrue(self.hosts[0].include_in_bulk)
        self.click(0, "switch")
        self.assertFalse(self.hosts[0].include_in_bulk)
        self.assertEqual(self.calls, [("toggle", self.hosts[0])])
        _settle(0.25)  # The knob slides across.
        self.assertEqual(self.list._states[id(self.hosts[0])].knob, 0.0)

    def test_edit_and_remove_report_their_host(self):
        self.click(1, "edit")
        self.click(1, "remove")
        self.assertEqual(self.calls, [("edit", self.hosts[1]), ("remove", self.hosts[1])])

    def test_dragging_off_a_control_cancels_it(self):
        self.list._on_press(_at(*self.middle(0, "remove")))
        self.list._on_release(_at(*self.middle(1)))
        self.assertEqual(self.calls, [])

    def test_hover_follows_the_pointer(self):
        self.list._on_motion(_at(*self.middle(1, "edit")))
        card, part = self.list._hover
        self.assertIs(card.host, self.hosts[1])
        self.assertEqual(part, "edit")
        _settle(0.2)
        self.list._on_leave(None)
        self.assertEqual(self.list._hover, (None, ""))
        _settle(0.2)


class TestSelection(HostListCase):
    def test_the_selected_card_takes_the_raised_fill(self):
        self.list.set_active(self.hosts[1])
        _settle(0.25)
        self.assertEqual(self.list._states[id(self.hosts[1])].fill.lower(),
                         theme.SURFACE_2.lower())
        self.assertEqual(self.list._states[id(self.hosts[0])].fill.lower(),
                         theme.SIDEBAR.lower())

    def test_connection_and_identity_marks_survive_a_redraw(self):
        self.list.set_connected(self.hosts[0])
        self.list.mark(self.hosts[1], theme.host_color(1), working=True)
        self.assertTrue(self.card(1).halo)
        self.assertFalse(self.card(0).halo)
        self.assertIsNotNone(self.list._pulse_job)
        _settle(0.2)  # The halo breathes without complaint.

        self.list.mark(self.hosts[1], theme.host_color(1), working=False)
        self.assertFalse(self.card(1).halo)
        self.list.clear_marks()
        self.assertEqual(self.list._marks, {})


class TestScrolling(HostListCase):
    COUNT = 30

    def test_content_taller_than_the_view_scrolls(self):
        self.assertGreater(self.list._max_offset(), 0)

    def test_the_wheel_glides_one_notch(self):
        self.list._on_wheel(_at(40, 40, delta=-120))
        self.assertLess(self.list._origin, self.list._px(60))  # Not there yet…
        _settle(0.6)
        self.assertEqual(self.list._origin, self.list._px(60))

    def test_scrolling_stops_at_both_ends(self):
        self.list._on_wheel(_at(40, 40, delta=120))
        _settle(0.1)
        self.assertEqual(self.list._origin, 0)
        for _ in range(60):
            self.list._on_wheel(_at(40, 40, delta=-120))
        _settle(1.0)
        self.assertEqual(self.list._origin, self.list._max_offset())

    def test_hit_testing_follows_the_scroll_position(self):
        self.list._scroll_to(self.list._max_offset(), animate=False)
        y = self.list.winfo_height() - self.list._px(20)
        card, part = self.list._locate(40, y)
        self.assertIs(card.host, self.hosts[-1])
        self.assertEqual(part, "body")

    def test_selecting_a_host_out_of_view_reveals_it(self):
        self.list.set_active(self.hosts[-1])
        _settle(1.0)
        card = self.card(-1)
        self.assertLessEqual(card.bottom - self.list._origin, self.list.winfo_height())
        self.assertGreater(self.list._origin, 0)

    def test_the_thumb_can_be_dragged(self):
        x = self.list.winfo_width() - 2
        self.assertEqual(self.list._locate(x, 10), (None, "thumb"))
        self.list._on_press(_at(x, 10))
        self.assertTrue(self.list._dragging)
        self.list._on_motion(_at(x, self.list.winfo_height() - 5))
        self.assertGreater(self.list._origin, 0)
        self.list._on_release(_at(x, self.list.winfo_height() - 5))
        self.assertFalse(self.list._dragging)
        _settle(0.2)


class TestGroups(HostListCase):
    COUNT = 5
    HEIGHT = 700  # Everything in view, so no drag has to scroll to its target.
    GROUPS = ("Prod", "Lab", "Empty")
    FILED = ("", "", "Prod", "Prod", "Lab")

    def test_sections_are_drawn_in_order_under_their_headers(self):
        self.assertEqual([h.group.name for h in self.list._headers], list(self.GROUPS))
        self.assertEqual([card.host for card in self.list._cards], self.hosts)
        prod, lab = self.header("Prod"), self.header("Lab")
        self.assertLess(self.card(1).bottom, prod.top)
        self.assertLess(prod.bottom, self.card(2).top)
        self.assertLess(self.card(3).bottom, lab.top)

    def test_a_host_of_an_unknown_group_is_shown_ungrouped(self):
        self.hosts[4].group = "Nowhere"
        self.list.refresh()
        self.assertLess(self.list._by_host[id(self.hosts[4])].bottom, self.header("Prod").top)

    def test_clicking_a_header_collapses_and_expands_its_group(self):
        point = _at(*self.on_header("Prod"))
        self.list._on_press(point)
        self.list._on_release(point)
        self.assertTrue(self.groups[0].collapsed)
        self.assertEqual(self.calls, [("group", "toggled", "Prod", None)])
        self.assertEqual([card.host for card in self.list._cards],
                         self.hosts[:2] + self.hosts[4:])
        point = _at(*self.on_header("Prod"))
        self.list._on_press(point)
        self.list._on_release(point)
        self.assertFalse(self.groups[0].collapsed)
        self.assertEqual(len(self.list._cards), 5)

    def fills(self, kind: str = "text") -> list[str]:
        """The colour of every item of one kind on the canvas."""
        return [self.list.itemcget(item, "fill") for item in self.list.find_all()
                if self.list.type(item) == kind]

    def test_a_group_wears_its_icon_and_colour(self):
        self.assertNotIn("#6fa8ff", [fill.lower() for fill in self.fills()])
        self.groups[0].icon, self.groups[0].color = "work", "#6FA8FF"
        self.list.refresh()
        texts = [self.list.itemcget(item, "text") for item in self.list.find_all()
                 if self.list.type(item) == "text"]
        self.assertIn(theme.group_icon("work"), texts)
        # The header's icon and count, and the icon of each of its two hosts.
        self.assertEqual([fill.lower() for fill in self.fills()].count("#6fa8ff"), 4)

    def test_a_host_with_its_own_colour_keeps_it_in_a_coloured_group(self):
        self.groups[0].color = "#6FA8FF"
        self.hosts[2].color = "#E58CFF"
        self.list.refresh()
        fills = [fill.lower() for fill in self.fills()]
        self.assertEqual(fills.count("#6fa8ff"), 3)
        self.assertEqual(fills.count("#e58cff"), 1)

    def test_editing_a_group_is_offered_from_its_menu(self):
        labels = [item[0] for item in self.list._group_menu(self.groups[0]) if item]
        self.assertIn("Edit group…", labels)
        edit = dict(item for item in self.list._group_menu(self.groups[0]) if item)["Edit group…"]
        edit()
        self.assertEqual(self.calls, [("group", "edit", "Prod", None)])

    def test_a_header_is_not_a_card(self):
        self.assertEqual(self.list._locate(*self.on_header("Lab")), (None, ""))
        self.assertIs(self.list._header_at(*self.on_header("Lab")).group, self.groups[1])
        self.list._on_motion(_at(*self.on_header("Lab")))
        self.assertIs(self.list._hover_header, self.header("Lab"))
        self.list._on_leave(None)
        self.assertIsNone(self.list._hover_header)


class TestDragging(HostListCase):
    COUNT = 5
    HEIGHT = 700
    GROUPS = ("Prod", "Lab", "Empty")
    FILED = ("", "", "Prod", "Prod", "Lab")

    def test_a_small_wobble_is_still_a_click(self):
        x, y = self.middle(0)
        self.list._on_press(_at(x, y))
        self.list._on_motion(_at(x + 2, y + 2))
        self.assertIsNone(self.list._reorder)
        self.list._on_release(_at(x + 2, y + 2))
        self.assertEqual(self.calls, [("select", self.hosts[0])])

    def test_dragging_a_host_does_not_select_it(self):
        self.drag(self.middle(0), self.on_header("Lab"))
        self.assertEqual([call[0] for call in self.calls], ["move"])

    def test_onto_a_header_joins_that_group(self):
        self.drag(self.middle(0), self.on_header("Lab"))
        self.assertEqual(self.calls, [("move", self.hosts[0], "Lab", None)])

    def test_onto_a_collapsed_or_empty_group(self):
        self.groups[0].collapsed = True
        self.list.refresh()
        self.drag(self.middle(0), self.on_header("Prod"))
        x, y = self.on_header("Empty")
        self.drag(self.middle(0), (x, y + self.list._px(24)))  # On its "drag here" row.
        self.assertEqual(self.calls, [("move", self.hosts[0], "Prod", None),
                                      ("move", self.hosts[0], "Empty", None)])

    def test_onto_the_top_half_of_a_card_goes_ahead_of_it(self):
        x, y = self.middle(3)
        self.drag(self.middle(0), (x, self.card(3).top - self.list._origin + 3))
        self.assertEqual(self.calls, [("move", self.hosts[0], "Prod", self.hosts[3])])

    def test_below_a_sections_last_card_goes_to_its_end(self):
        x, _y = self.middle(1)
        self.drag(self.middle(4), (x, self.card(1).bottom - self.list._origin + 2))
        self.assertEqual(self.calls, [("move", self.hosts[4], "", None)])

    def test_the_top_of_the_first_header_leaves_every_group(self):
        for host in self.hosts[:2]:
            host.group = "Lab"
        self.list.refresh()
        self.assertEqual(self.header("Prod").top, 0)
        self.assertIs(self.card(0).host, self.hosts[2])  # Prod's first, now on top.
        self.drag(self.middle(0), (self.list._px(60), 2))
        self.assertEqual(self.calls, [("move", self.hosts[2], "", None)])

    def test_a_marker_and_a_label_show_where_it_will_land(self):
        self.list._on_press(_at(*self.middle(0)))
        self.list._on_motion(_at(*self.on_header("Lab")))
        self.assertEqual(self.list._reorder, ("host", self.hosts[0]))
        self.assertIs(self.list._drop[-1], self.header("Lab"))
        shown = [self.list.type(item) for item in self.list.find_withtag("drop")]
        self.assertEqual(shown, ["image", "image", "text"])
        self.list.refresh()  # As an update check reporting in mid-drag would.
        self.assertTrue(self.list.find_withtag("drop"))
        self.list._on_release(_at(*self.on_header("Lab")))
        self.assertEqual(self.list.find_withtag("drop"), ())

    def test_escape_abandons_a_drag(self):
        self.list._on_press(_at(*self.middle(0)))
        self.list._on_motion(_at(*self.on_header("Lab")))
        self.list._finish_reorder(commit=False)
        self.list._on_release(_at(*self.on_header("Lab")))
        self.assertEqual(self.calls, [])
        self.assertEqual(self.list.find_withtag("drop"), ())

    def test_a_group_is_dragged_by_its_header(self):
        x, y = self.on_header("Lab")
        self.drag((x, y), (x, self.header("Prod").top - self.list._origin + 2))
        self.assertEqual(self.calls, [("move group", "Lab", "Prod")])

    def test_a_group_dropped_below_the_rest_goes_last(self):
        x, y = self.on_header("Prod")
        self.drag((x, y), (x, self.list._content - self.list._origin - 2))
        self.assertEqual(self.calls, [("move group", "Prod", None)])

    def test_nothing_can_be_dragged_during_a_fleet_wide_run(self):
        self.list.mark(self.hosts[1], theme.host_color(1), working=True)
        self.drag(self.middle(0), self.on_header("Lab"))
        self.assertEqual(self.calls, [])
        self.list.clear_marks()

    def test_a_list_built_without_move_handlers_cannot_be_dragged(self):
        plain = HostList(_root, on_select=lambda h: self.calls.append(("select", h)),
                         on_edit=lambda h: None, on_remove=lambda h: None)
        try:
            plain.pack(fill="both", expand=True)
            plain.set_hosts(self.hosts)
            _root.update()
            self.assertFalse(plain._may_reorder("host"))
            self.assertFalse(plain._may_reorder("group"))
        finally:
            plain.destroy()


if __name__ == "__main__":
    unittest.main()
