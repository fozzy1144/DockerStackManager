"""The file tree, terminal and workspace, driven as real widgets.

These need a display; without one they are skipped. The window is parked
off-screen, the "host" is a dictionary, and its shell is a queue.
"""

import queue
import time
import tkinter as tk
import unittest

from core.remote_files import RemoteEntry, is_within, join, sort_entries
from gui import dialogs, theme
from gui.file_tree import FileTree
from gui.terminal_view import TerminalView
from gui.workspace import Workspace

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
    _root.geometry("1000x700-4000-4000")
    _root.update()


def tearDownModule():
    if _root is not None:
        _root.destroy()


def _settle(seconds: float = 0.15) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _root.update()
        time.sleep(0.005)


def _wait(condition, seconds: float = 3.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _root.update()
        if condition():
            return True
        time.sleep(0.005)
    return False


FILES = {
    "/home/me": None,
    "/home/me/stacks": None,
    "/home/me/stacks/media": None,
    "/home/me/stacks/media/compose.yaml": "services:\n  app:\n    image: nginx\n",
    "/home/me/stacks/media/.env": "TZ=UTC\r\nPUID=1000\r\n",
    "/home/me/notes.md": "# Notes\n",
    "/home/me/logo.png": b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR",
    "/home/me/big.log": "x" * 64,
    "/etc": None,
    "/etc/hostname": "box\n",
}


def _listing(files, path):
    if path == "/root":
        return None, "Permission denied"
    if files.get(path, "") is not None:
        return None, "No such file or directory"
    names = {p[len(path.rstrip("/")) + 1:].split("/")[0]
             for p in files if is_within(p, path) and p != path}
    return sort_entries([
        RemoteEntry(name, join(path, name), is_dir=files[join(path, name)] is None)
        for name in names]), ""


class FakeChannel:
    def __init__(self):
        self.out: queue.Queue = queue.Queue()
        self.sent: list[bytes] = []
        self.sizes: list[tuple[int, int]] = []
        self.closed = False

    def recv(self, _count):
        while not self.closed:
            try:
                return self.out.get(timeout=0.05)
            except queue.Empty:
                continue
        return b""

    def sendall(self, data):
        self.sent.append(data)

    def resize_pty(self, width, height):
        self.sizes.append((width, height))

    def close(self):
        self.closed = True


class FakeSSH:
    def __init__(self):
        self.files = dict(FILES)
        self.channels: list[FakeChannel] = []
        self.written: list[tuple[str, str, bool]] = []
        self.shell_error = ""

    def home_dir(self):
        return "/home/me"

    def list_dir(self, path):
        return _listing(self.files, path)

    def is_dir(self, path):
        return path in self.files and self.files[path] is None

    def read_file(self, path, limit):
        content = self.files.get(path)
        if content is None:
            return None, "No such file or directory"
        data = content if isinstance(content, bytes) else content.encode()
        if path.endswith("big.log"):
            return None, "too large (9999999 bytes)"
        return data, ""

    def write_text(self, path, content, backup=True):
        self.written.append((path, content, backup))
        if path.startswith("/etc"):
            return False, "Permission denied"
        self.files[path] = content
        return True, ""

    def open_shell(self, cols=80, rows=24):
        if self.shell_error:
            return None, self.shell_error
        channel = FakeChannel()
        self.channels.append(channel)
        return channel, ""


# ── File tree ───────────────────────────────────────────────────────────────


class TestFileTree(unittest.TestCase):
    def setUp(self):
        self.files = dict(FILES)
        self.pending: list = []
        self.opened: list[str] = []
        self.keys: list = []
        self.menus: list = []
        self.deferred = False

        def load(path, done):
            if self.deferred:
                self.pending.append((path, done))
            else:
                done(*_listing(self.files, path))

        self.tree = FileTree(_root, load=load, on_open=lambda e: self.opened.append(e.path),
                             on_menu=lambda entry, _event: self.menus.append(entry),
                             on_key=lambda action, entry: self.keys.append((action, entry.name)))
        self.tree.pack(fill="both", expand=True)
        _settle(0.1)

    def tearDown(self):
        self.tree.destroy()

    def names(self):
        return [(row.depth, row.node.entry.name if row.node else f"<{row.note}>")
                for row in self.tree._rows]

    def click(self, name, button=1):
        tree = self.tree
        index = next(i for i, row in enumerate(tree._rows)
                     if row.node is not None and row.node.entry.name == name)
        y = index * tree._px(26) - tree._offset + 4
        tree.canvas.event_generate(f"<ButtonPress-{button}>" if button == 1 else "<Button-3>",
                                   x=50, y=y)
        _settle(0.05)

    def test_root_lists_folders_first(self):
        self.tree.set_root("/home/me")
        self.assertEqual(self.tree.root, "/home/me")
        self.assertEqual(self.names(), [(0, "stacks"), (0, "big.log"), (0, "logo.png"),
                                        (0, "notes.md")])
        self.assertIsNone(self.tree.selected)

    def test_clicking_a_folder_opens_then_closes_it(self):
        self.tree.set_root("/home/me")
        self.click("stacks")
        self.assertEqual(self.names()[:2], [(0, "stacks"), (1, "media")])
        self.assertEqual(self.tree.selected.path, "/home/me/stacks")
        self.click("stacks")
        self.assertNotIn((1, "media"), self.names())
        self.assertEqual(self.opened, [])

    def test_clicking_a_file_opens_it(self):
        self.tree.set_root("/home/me")
        self.click("notes.md")
        self.assertEqual(self.opened, ["/home/me/notes.md"])
        self.assertEqual(self.tree.selected.name, "notes.md")

    def test_a_folder_shows_loading_until_its_listing_arrives(self):
        self.tree.set_root("/home/me")
        self.deferred = True
        self.click("stacks")
        self.assertEqual(self.names()[1], (1, "<Loading…>"))
        path, done = self.pending.pop()
        done(*_listing(self.files, path))
        self.assertEqual(self.names()[1], (1, "media"))

    def test_empty_and_unreadable_folders_say_so(self):
        self.files["/home/me/empty"] = None
        self.files["/root"] = None
        self.tree.set_root("/home/me")
        self.click("empty")
        self.assertIn((1, "<Empty>"), self.names())
        self.tree.set_root("/root")
        self.assertEqual(self.names(), [(0, "<Permission denied>")])
        self.assertTrue(self.tree._rows[0].failed)

    def test_a_listing_for_an_old_root_is_dropped(self):
        self.deferred = True
        self.tree.set_root("/home/me")
        _path, stale = self.pending.pop()
        self.deferred = False
        self.tree.set_root("/etc")
        stale(*_listing(self.files, "/home/me"))
        self.assertEqual(self.names(), [(0, "hostname")])

    def test_refresh_keeps_open_folders_open_and_picks_up_changes(self):
        self.tree.set_root("/home/me")
        self.click("stacks")
        self.click("media")
        self.files["/home/me/stacks/media/new.txt"] = ""
        self.files["/home/me/zz.txt"] = ""
        self.tree.refresh()
        names = self.names()
        self.assertIn((2, "new.txt"), names)
        self.assertIn((0, "zz.txt"), names)
        self.assertIn((2, "compose.yaml"), names)

    def test_rename_carries_open_folders_and_the_selection(self):
        self.tree.set_root("/home/me")
        self.click("stacks")
        self.click("media")
        for path in [p for p in self.files if is_within(p, "/home/me/stacks")]:
            self.files["/home/me/apps" + path[len("/home/me/stacks"):]] = self.files.pop(path)
        self.tree.renamed("/home/me/stacks", "/home/me/apps")
        self.tree.refresh()
        self.assertEqual(self.names()[:3], [(0, "apps"), (1, "media"), (2, "compose.yaml")])
        self.assertEqual(self.tree.selected.path, "/home/me/apps/media")

    def test_keyboard_walks_the_tree(self):
        tree = self.tree
        tree.set_root("/home/me")
        tree.canvas.focus_force()
        _settle(0.05)

        def press(key):
            tree.canvas.event_generate(f"<{key}>")
            _settle(0.03)

        press("Down")
        self.assertEqual(tree.selected.name, "stacks")
        press("Right")                      # opens it
        press("Right")                      # steps into it
        self.assertEqual(tree.selected.name, "media")
        press("Left")                       # a closed folder: out to its parent
        self.assertEqual(tree.selected.name, "stacks")
        press("Left")                       # closes it
        self.assertNotIn((1, "media"), self.names())
        press("Down")
        press("Return")
        self.assertEqual(self.opened, ["/home/me/big.log"])
        press("F2")
        press("Delete")
        self.assertEqual(self.keys, [("rename", "big.log"), ("delete", "big.log")])
        press("Up")
        press("Up")                         # already at the top: stays
        self.assertEqual(tree.selected.name, "stacks")

    def test_right_click_selects_and_reports_the_entry_or_empty_space(self):
        self.tree.set_root("/home/me")
        self.click("notes.md", button=3)
        self.assertEqual(self.menus[-1].name, "notes.md")
        self.assertEqual(self.tree.selected.name, "notes.md")
        self.tree.canvas.event_generate("<Button-3>", x=50, y=self.tree._px(26) * 8)
        self.assertIsNone(self.menus[-1])

    def test_a_long_folder_scrolls_and_only_draws_what_shows(self):
        for index in range(3000):
            self.files[f"/home/me/file{index:04}.txt"] = ""
        self.tree.set_root("/home/me")
        _settle(0.05)
        self.assertEqual(len(self.tree._rows), 3004)
        self.assertLess(len(self.tree.canvas.find_all()), 200)
        self.tree.canvas.event_generate("<MouseWheel>", delta=-1200)
        _settle(0.05)
        self.assertGreater(self.tree._offset, 0)
        self.tree._on_scrollbar("moveto", "1.0")
        last = self.tree._rows[-1]
        self.assertLessEqual(self.tree._offset,
                             len(self.tree._rows) * self.tree._px(26))
        self.assertEqual(last.node.entry.name, "notes.md")

    def test_clear(self):
        self.tree.set_root("/home/me")
        self.tree.clear()
        self.assertEqual((self.tree.root, self.names()), ("", []))


# ── Terminal ────────────────────────────────────────────────────────────────


class TestTerminalView(unittest.TestCase):
    def setUp(self):
        self.titles: list[str] = []
        self.exits: list[bool] = []
        self.view = TerminalView(_root, on_title=self.titles.append,
                                 on_exit=lambda: self.exits.append(True))
        self.view.pack(fill="both", expand=True)
        _settle(0.2)
        self.channel = FakeChannel()
        self.view.attach(self.channel)

    def tearDown(self):
        self.view.destroy()

    def shown(self):
        return [line for line in self.view.screen.display() if line.strip()]

    def test_fits_the_grid_to_the_widget_and_tells_the_host(self):
        screen = self.view.screen
        self.assertGreater(screen.cols, 40)
        self.assertGreater(screen.rows, 10)
        lines = int(self.view.text.index("end-1c").split(".")[0])
        self.assertEqual(lines, len(screen.history) + screen.rows)

    def test_output_reaches_the_screen_and_the_widget(self):
        self.channel.out.put(b"\x1b]0;me@box: ~\x07\x1b[1;32mme@box\x1b[0m:~$ hello")
        self.assertTrue(_wait(lambda: self.shown() == ["me@box:~$ hello"]))
        self.assertEqual(self.view.text.get("1.0", "1.end").rstrip(), "me@box:~$ hello")
        self.assertEqual(self.titles[-1], "me@box: ~")
        self.assertEqual(self.view.title, "me@box: ~")

    def test_a_multibyte_character_split_across_reads_survives(self):
        data = "naïve — ✓".encode()
        self.channel.out.put(data[:3])
        self.channel.out.put(data[3:8])
        self.channel.out.put(data[8:])
        self.assertTrue(_wait(lambda: self.shown() == ["naïve — ✓"]), self.shown())

    def test_scrollback_keeps_one_widget_line_per_row(self):
        self.channel.out.put("".join(f"line {n}\r\n" for n in range(200)).encode())
        self.assertTrue(_wait(lambda: len(self.view.screen.history) > 150))
        _settle(0.1)
        screen = self.view.screen
        lines = int(self.view.text.index("end-1c").split(".")[0])
        self.assertEqual(lines, len(screen.history) + screen.rows)
        self.assertEqual(self.view.text.get("1.0", "1.end").rstrip(), "line 0")

    def test_keys_are_sent_as_the_shell_expects(self):
        text = self.view.text
        text.focus_force()
        _settle(0.05)
        for keysym in ("l", "s", "Return", "Up", "BackSpace", "Tab"):
            text.event_generate("<Key>", keysym=keysym)
        text.event_generate("<Control-Key>", keysym="c")
        _settle(0.05)
        self.assertEqual(b"".join(self.channel.sent), b"ls\r\x1b[A\x7f\t\x03")
        self.assertEqual(text.get("1.0", "end").strip(), "")  # Nothing typed into the widget.

    def test_paste_is_bracketed_only_when_the_program_asked(self):
        self.view.clipboard_clear()
        self.view.clipboard_append("a\nb")
        self.view.paste()
        self.channel.out.put(b"\x1b[?2004h")
        self.assertTrue(_wait(lambda: self.view.screen.bracketed_paste))
        self.view.paste()
        self.assertEqual(self.channel.sent, [b"a\rb", b"\x1b[200~a\rb\x1b[201~"])

    def test_the_shell_ending_is_reported_once(self):
        self.assertTrue(self.view.alive)
        self.channel.out.put(b"logout\r\n")
        self.channel.close()
        self.assertTrue(_wait(lambda: self.exits == [True]))
        self.assertFalse(self.view.alive)
        self.view.send("x")  # Ignored: there is nobody to send it to.
        _settle(0.1)
        self.assertEqual(self.exits, [True])

    def test_closing_the_view_closes_the_channel(self):
        self.view.close()
        self.assertTrue(self.channel.closed)
        _settle(0.1)
        self.assertEqual(self.exits, [])  # We closed it; that is not the shell exiting.


# ── Workspace ───────────────────────────────────────────────────────────────


class TestWorkspace(unittest.TestCase):
    def setUp(self):
        self.logged: list[str] = []
        self.toasts: list[tuple] = []
        self.answers: list[bool] = []
        self._real = (dialogs.toast, dialogs.askyesno)
        dialogs.toast = lambda _window, message, tone="success", **_k: self.toasts.append(
            (tone, message))
        dialogs.askyesno = lambda *_a, **_k: self.answers.pop(0)
        self.ssh = FakeSSH()
        self.ws = Workspace(_root, lambda message, *_level: self.logged.append(message))
        self.ws.pack(fill="both", expand=True)
        _settle(0.1)

    def tearDown(self):
        self.ws.detach()
        self.ws.destroy()
        dialogs.toast, dialogs.askyesno = self._real
        _settle(0.05)

    def attach(self):
        self.ws.attach(self.ssh, "box")
        self.assertTrue(_wait(lambda: self.ws._tree.root == "/home/me" and self.ws._tree._rows
                              and self.ws._tree._rows[0].node is not None))

    def open(self, path):
        self.ws.open_file(path)
        self.assertTrue(_wait(lambda: path in self.ws._documents
                              and self.ws._documents[path].editor is not None), path)
        return self.ws._documents[path].editor

    def test_starts_empty_and_says_why(self):
        self.assertFalse(self.ws.attached)
        self.assertEqual(self.ws._placeholder_title.cget("text"), "Not connected")
        self.assertEqual(str(self.ws._location.cget("state")), "disabled")
        self.ws.new_terminal()
        self.ws.open_file("/x")
        self.ws.save()
        self.assertEqual((self.ws._terminals, self.ws._documents), ([], {}))

    def test_attach_browses_home_and_opens_a_terminal_once_shown(self):
        self.attach()
        self.assertEqual(self.ws._location.get(), "/home/me")
        self.assertEqual(self.ws._terminals, [])
        self.ws.shown()
        self.assertTrue(_wait(lambda: len(self.ssh.channels) == 1))
        self.assertTrue(_wait(lambda: self.ws._active_terminal.alive))
        self.ws.shown()  # Coming back to the view does not open a second one.
        _settle(0.3)
        self.assertEqual(len(self.ws._terminals), 1)

    def test_open_edit_and_save_a_file(self):
        self.attach()
        path = "/home/me/stacks/media/compose.yaml"
        editor = self.open(path)
        self.assertEqual(editor.get_text(), FILES[path])
        self.assertEqual(self.ws.unsaved(), [])
        editor.text.insert("1.0", "# top\n")
        _settle(0.1)
        self.assertEqual(self.ws.unsaved(), ["compose.yaml"])
        self.ws.save()
        self.assertTrue(_wait(lambda: self.ws.unsaved() == []))
        self.assertEqual(self.ssh.written, [(path, "# top\n" + FILES[path], False)])
        self.assertIn(f"Saved {path}.", self.logged)

    def test_windows_line_endings_are_put_back_on_save(self):
        self.attach()
        path = "/home/me/stacks/media/.env"
        editor = self.open(path)
        self.assertEqual(editor.get_text(), "TZ=UTC\nPUID=1000\n")
        editor.text.insert("end-1c", "X=1\n")
        self.ws.save()
        self.assertTrue(_wait(lambda: bool(self.ssh.written)))
        self.assertEqual(self.ssh.written[0][1], "TZ=UTC\r\nPUID=1000\r\nX=1\r\n")

    def test_a_failed_save_keeps_the_file_modified(self):
        self.attach()
        editor = self.open("/etc/hostname")
        editor.text.insert("1.0", "x")
        self.ws.save()
        self.assertTrue(_wait(lambda: bool(self.toasts)))
        self.assertEqual(self.toasts[-1], ("error", "Could not save hostname"))
        self.assertEqual(self.ws.unsaved(), ["hostname"])

    def test_binary_large_and_missing_files_are_refused_politely(self):
        self.attach()
        for path, tone, message in (
            ("/home/me/logo.png", "warning", "logo.png is not a text file"),
            ("/home/me/big.log", "warning", "big.log is too large to edit"),
            ("/home/me/gone.txt", "error", "Could not open gone.txt"),
        ):
            self.ws.open_file(path)
            self.assertTrue(_wait(lambda: path not in self.ws._documents and self.toasts
                                  and self.toasts[-1] == (tone, message)), path)
        self.assertEqual(self.ws._placeholder_title.cget("text"), "No file open")

    def test_opening_a_file_twice_switches_to_its_tab(self):
        self.attach()
        first = "/home/me/notes.md"
        self.open(first)
        self.open("/etc/hostname")
        self.assertEqual(self.ws._active_path, "/etc/hostname")
        self.ws.open_file(first)
        self.assertEqual(self.ws._active_path, first)
        self.assertEqual(len(self.ws._documents), 2)

    def test_closing_a_modified_tab_asks_first(self):
        self.attach()
        path = "/home/me/notes.md"
        self.open(path).text.insert("1.0", "x")
        _settle(0.05)
        self.answers = [False]
        self.ws.close_document(path)
        self.assertIn(path, self.ws._documents)
        self.answers = [True]
        self.ws.close_document(path)
        self.assertEqual(self.ws._documents, {})

    def test_confirm_discard_only_asks_when_something_is_unsaved(self):
        self.attach()
        self.assertTrue(self.ws.confirm_discard("disconnect"))  # No dialog: answers is empty.
        self.open("/home/me/notes.md").text.insert("1.0", "x")
        _settle(0.05)
        self.answers = [False]
        self.assertFalse(self.ws.confirm_discard("disconnect"))

    def test_location_field_changes_the_root_and_understands_home(self):
        self.attach()
        self.ws._go_to("/etc")
        self.assertTrue(_wait(lambda: self.ws._tree.root == "/etc"))
        self.ws._go_to("~/stacks")
        self.assertTrue(_wait(lambda: self.ws._tree.root == "/home/me/stacks"))
        self.ws._go_to("/nowhere")
        self.assertTrue(_wait(lambda: self.toasts and self.toasts[-1][1] == "No such folder"))
        self.assertEqual(self.ws._tree.root, "/home/me/stacks")
        self.ws._go_up()
        self.assertEqual(self.ws._tree.root, "/home/me")

    def test_terminals_open_in_a_folder_close_and_follow_the_shell(self):
        self.attach()
        self.ws.new_terminal("/home/me/it's here")
        self.assertTrue(_wait(lambda: len(self.ssh.channels) == 1 and self.ssh.channels[0].sent))
        self.assertEqual(self.ssh.channels[0].sent[0],
                         b""" cd -- '/home/me/it'"'"'s here'\r""")
        self.ws.new_terminal()
        self.assertTrue(_wait(lambda: len(self.ssh.channels) == 2))
        self.assertEqual(len(self.ws._terminals), 2)
        self.assertIs(self.ws._active_terminal, self.ws._terminals[1])
        # The second shell exits by itself: its tab goes, the first takes over.
        self.ssh.channels[1].close()
        self.assertTrue(_wait(lambda: len(self.ws._terminals) == 1))
        self.assertIs(self.ws._active_terminal, self.ws._terminals[0])
        self.ws._close_terminal(self.ws._active_terminal)
        self.assertTrue(self.ssh.channels[0].closed)
        self.assertIsNone(self.ws._active_terminal)

    def test_a_refused_shell_is_reported_and_leaves_no_tab(self):
        self.attach()
        self.ssh.shell_error = "Channel request denied"
        self.ws.new_terminal()
        self.assertTrue(_wait(lambda: self.toasts
                              and self.toasts[-1] == ("error", "Could not open a terminal")))
        self.assertEqual(self.ws._terminals, [])

    def test_detach_closes_everything_and_drops_late_results(self):
        self.attach()
        self.open("/home/me/notes.md")
        self.ws.new_terminal()
        self.assertTrue(_wait(lambda: len(self.ssh.channels) == 1))
        self.ws.open_file("/etc/hostname")  # Still loading when the session ends.
        self.ws.detach()
        _settle(0.3)
        self.assertTrue(self.ssh.channels[0].closed)
        self.assertEqual((self.ws._documents, self.ws._terminals), ({}, []))
        self.assertEqual(self.ws._tree.root, "")
        self.assertEqual(self.ws._placeholder_title.cget("text"), "Not connected")


if __name__ == "__main__":
    unittest.main()
