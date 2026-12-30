"""The group dialog, built for real and driven through its widgets.

Needs a display; skipped without one. The window is parked off-screen.
"""

import time
import tkinter as tk
import unittest

from gui import theme
from gui.group_dialog import GroupDialog
from gui.look_picker import LookPicker
from models import groups
from models.groups import Group

_root = None


def setUpModule():
    global _root
    try:
        import customtkinter as ctk

        _root = ctk.CTk()
    except tk.TclError as exc:  # No display to draw on.
        raise unittest.SkipTest(f"no display: {exc}")
    theme._font_cache.clear()
    theme._tk_font_cache.clear()
    _root.geometry("600x400-4000-4000")
    _root.update()


def tearDownModule():
    if _root is not None:
        # Closed dialogs leave short timers behind; let them run out first.
        deadline = time.perf_counter() + 0.5
        while time.perf_counter() < deadline:
            _root.update()
            time.sleep(0.01)
        _root.destroy()


class TestLookPicker(unittest.TestCase):
    def picker(self, **kwargs) -> LookPicker:
        picker = LookPicker(_root, icons=theme.GROUP_ICONS, glyph=theme.group_icon, **kwargs)
        self.addCleanup(picker.destroy)
        return picker

    def test_the_default_icon_is_saved_as_nothing(self):
        picker = self.picker(icon="work", color="#6FA8FF")
        self.assertEqual((picker.icon, picker.color), ("work", "#6FA8FF"))
        picker._icon_buttons[theme.GROUP_ICONS[0]].invoke()
        self.assertEqual(picker.icon, "")

    def test_an_unknown_icon_shows_as_the_default(self):
        self.assertEqual(self.picker(icon="from-a-newer-version").icon, "")

    def test_picking_reports_the_change(self):
        seen = []
        picker = self.picker(on_change=lambda: seen.append((picker.icon, picker.color)))
        picker._icon_buttons["flag"].invoke()
        picker._color_buttons[theme.HOST_COLORS[2]].invoke()
        picker._color_buttons[""].invoke()
        self.assertEqual(seen, [("flag", ""), ("flag", theme.HOST_COLORS[2]), ("flag", "")])


class TestGroupDialog(unittest.TestCase):
    def dialog(self, **kwargs) -> GroupDialog:
        dialog = GroupDialog(_root, **kwargs)
        self.addCleanup(lambda: dialog.winfo_exists() and dialog.destroy())
        _root.update()
        return dialog

    def test_a_new_group_is_named_and_dressed(self):
        dialog = self.dialog()
        dialog._name_var.set("  Production ")
        dialog._look._icon_buttons["work"].invoke()
        dialog._look._color_buttons[theme.HOST_COLORS[0]].invoke()
        self.assertEqual(dialog._preview_name.cget("text"), "Production")
        self.assertEqual(dialog._preview_icon.cget("text"), theme.group_icon("work"))
        dialog._accept()
        self.assertEqual(dialog.result, {"name": "Production", "icon": "work",
                                         "color": theme.HOST_COLORS[0]})

    def test_an_existing_group_opens_with_its_look(self):
        group = Group("Lab", icon="education", color=theme.HOST_COLORS[3])
        dialog = self.dialog(group=group, members=4)
        self.assertEqual(dialog._preview_count.cget("text"), "4")
        dialog._accept()
        self.assertEqual(dialog.result, {"name": "Lab", "icon": "education",
                                         "color": theme.HOST_COLORS[3]})

    def test_a_refused_name_keeps_the_dialog_open(self):
        existing = [Group("Prod")]
        dialog = self.dialog(validate=lambda text: groups.name_error(existing, text))
        dialog._name_var.set("prod")
        dialog._accept()
        self.assertIsNone(dialog.result)
        self.assertIn("Prod", dialog._error.cget("text"))
        dialog._name_var.set("Staging")
        self.assertEqual(dialog._error.cget("text"), "")
        dialog._accept()
        self.assertEqual(dialog.result["name"], "Staging")

    def test_backing_out_changes_nothing(self):
        dialog = self.dialog(group=Group("Lab"))
        dialog._close()
        self.assertIsNone(dialog.result)


if __name__ == "__main__":
    unittest.main()
