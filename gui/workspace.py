"""The workspace: a file explorer, an editor with tabs, and terminals, on one host.

Laid out the way an editor is — files down the left, what you are editing beside
them, a terminal underneath — because that is where anyone who has used one
will look. Everything here works over the session the main window already holds:
terminals are extra channels on it and files travel over its SFTP channel, so
opening the workspace asks for no second login.

Nothing in this module talks to the host on the UI thread. Each operation runs
on a worker and hands its result back with :meth:`Workspace._run`, which drops
results that arrive after the session they belonged to has gone.
"""

import os
import queue
import shlex
import tkinter as tk
from dataclasses import dataclass
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from core import remote_files
from core.remote_files import RemoteEntry
from core.ssh_client import SSHClient
from gui import dialogs, theme
from gui.code_editor import CodeEditor
from gui.compose_editor import _FindBar
from gui.file_tree import FileTree
from gui.host_list import _context_menu
from gui.terminal_view import TerminalView

Logger = Callable[..., None]

_LANGUAGES = {
    "yaml": "YAML", "json": "JSON", "env": "Environment", "script": "Script",
    "config": "Config", "docker": "Dockerfile", "text": "Plain text",
}
_POLL_MS = 15
_HIGHLIGHTED = remote_files.HASH_COMMENT_KINDS | {"json"}
"""Kinds the editor's highlighter (built for YAML) colours sensibly."""


@dataclass(slots=True)
class _Document:
    """One open file."""

    path: str
    editor: Optional[CodeEditor] = None
    """``None`` while the file is still being fetched."""
    crlf: bool = False
    """Whether the file used Windows line endings, to be put back on save."""
    saving: bool = False


class _Tabs(ctk.CTkFrame):
    """A strip of closable tabs. Rebuilt from scratch on :meth:`show` — there
    are never many — so it holds no state of its own."""

    def __init__(self, parent, *, on_select: Callable[[str], None],
                 on_close: Callable[[str], None]):
        super().__init__(parent, fg_color="transparent", height=32)
        self._on_select = on_select
        self._on_close = on_close

    def show(self, items: list[tuple[str, str, bool, str]], active: str) -> None:
        """``items`` are ``(key, title, modified, tooltip)``."""
        for child in self.winfo_children():
            child.destroy()
        for key, title, modified, tip in items:
            current = key == active
            tab = ctk.CTkFrame(self, corner_radius=7, height=28,
                               fg_color=theme.SURFACE_3 if current else "transparent")
            tab.pack(side="left", padx=(0, 2))
            label = ctk.CTkButton(
                tab, text=("●  " if modified else "") + theme.fit_text(title, 22, len),
                command=lambda k=key: self._on_select(k), height=26, width=20,
                corner_radius=7, fg_color="transparent", font=theme.font("small"),
                hover_color=theme.SURFACE_3 if current else theme.SURFACE_2,
                text_color=theme.TEXT if current else theme.TEXT_2,
            )
            label.pack(side="left", padx=(4, 0), pady=1)
            close = theme.icon_button(tab, "close", lambda k=key: self._on_close(k), size=20,
                                      color=theme.TEXT_3)
            close.pack(side="left", padx=(0, 4))
            if tip:
                theme.Tooltip(label, tip)


class Workspace(ctk.CTkFrame):
    """Explorer, editor and terminal for the connected host.

    :meth:`attach` gives it a session; :meth:`detach` takes it away again.
    ``log`` writes to the main window's activity log.
    """

    def __init__(self, parent, log: Logger):
        super().__init__(parent, fg_color="transparent", corner_radius=0)
        self._log = log
        self._ssh: Optional[SSHClient] = None
        self._host_name = ""
        self._home = "/"
        self._session = 0
        """Bumped on attach and detach; results from an older session are dropped."""
        self._documents: dict[str, _Document] = {}
        self._active_path = ""
        self._terminals: list[TerminalView] = []
        self._terminal_names: dict[TerminalView, str] = {}
        self._active_terminal: Optional[TerminalView] = None
        self._terminal_count = 0
        self._menu: Optional[tk.Menu] = None
        self._shown = False
        self._tab_state: tuple = ()
        self._results: queue.SimpleQueue = queue.SimpleQueue()
        self._outstanding = 0
        self._poll_job: Optional[str] = None

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        sash = dict(bg=theme.BG, bd=0, sashwidth=round(8 * theme.widget_scale(self)),
                    sashrelief="flat", opaqueresize=True)
        self._columns = tk.PanedWindow(self, orient="horizontal", **sash)
        self._columns.grid(row=0, column=0, sticky="nsew")
        self._build_explorer()
        self._stack = tk.PanedWindow(self._columns, orient="vertical", **sash)
        self._columns.add(self._stack, minsize=320, stretch="always")
        self._build_editor()
        self._build_terminal_panel()
        self._show_editor_state()
        self._show_terminal_state()
        self._update_explorer_state()

    # ── Construction ────────────────────────────────────────────────────────

    def _build_explorer(self) -> None:
        panel = theme.card(self._columns, fg_color=theme.SIDEBAR)
        self._columns.add(panel, minsize=180, width=round(260 * theme.widget_scale(self)),
                          stretch="never")
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(panel, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=(14, 8), pady=(10, 4))
        header.grid_columnconfigure(0, weight=1)
        theme.overline(header, "Explorer").grid(row=0, column=0, sticky="w")
        self._explorer_buttons = []
        for column, (glyph, tip, command) in enumerate((
            ("new_file", "New file", lambda: self._new_item(folder=False)),
            ("new_group", "New folder", lambda: self._new_item(folder=True)),
            ("upload", "Upload files here", self._upload),
            ("refresh", "Refresh", lambda: self._tree.refresh()),
        ), start=1):
            button = theme.icon_button(header, glyph, command, size=24)
            button.grid(row=0, column=column, padx=(2, 0))
            theme.Tooltip(button, tip)
            self._explorer_buttons.append(button)

        location = ctk.CTkFrame(panel, fg_color="transparent")
        location.grid(row=1, column=0, sticky="ew", padx=(10, 10), pady=(0, 6))
        location.grid_columnconfigure(1, weight=1)
        up = theme.icon_button(location, "up", self._go_up, size=26)
        up.grid(row=0, column=0, padx=(0, 4))
        theme.Tooltip(up, "Up one folder")
        self._explorer_buttons.append(up)
        self._location = ctk.CTkEntry(location, height=28, font=theme.font("small"),
                                      placeholder_text="Folder path")
        self._location.grid(row=0, column=1, sticky="ew")
        self._location.bind("<Return>", lambda _e: self._go_to(self._location.get()))
        theme.Tooltip(self._location, "Type a folder path and press Enter (~ is your home)")

        self._tree = FileTree(panel, load=self._list_dir, on_open=self._open_entry,
                              on_menu=self._tree_menu, on_key=self._tree_key)
        self._tree.grid(row=2, column=0, sticky="nsew", padx=1, pady=(0, 8))
        self._explorer_hint = theme.caption(
            panel, "Connect to browse this host's files.", role="small", justify="left",
            wraplength=200)

    def _build_editor(self) -> None:
        panel = theme.card(self._stack)
        self._stack.add(panel, minsize=140, stretch="always")
        panel.grid_rowconfigure(2, weight=1)
        panel.grid_columnconfigure(0, weight=1)
        self._editor_panel = panel

        self._tabs = _Tabs(panel, on_select=self._activate, on_close=self.close_document)
        self._tabs.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        self._find_bar = _FindBar(panel, self._current_editor, on_close=self._hide_find)

        self._editor_area = ctk.CTkFrame(panel, fg_color="transparent")
        self._editor_area.grid(row=2, column=0, sticky="nsew", padx=1)
        self._editor_area.grid_rowconfigure(0, weight=1)
        self._editor_area.grid_columnconfigure(0, weight=1)

        self._placeholder = ctk.CTkFrame(self._editor_area, fg_color="transparent")
        box = ctk.CTkFrame(self._placeholder, fg_color="transparent")
        box.place(relx=0.5, rely=0.5, anchor="center")
        self._placeholder_title = theme.heading(box, "", role="heading")
        self._placeholder_title.pack()
        self._placeholder_text = ctk.CTkLabel(
            box, text="", font=theme.font("small"), text_color=theme.TEXT_3, justify="center")
        self._placeholder_text.pack(pady=(6, 0))

        theme.divider(panel).grid(row=3, column=0, sticky="ew", padx=1)
        strip = ctk.CTkFrame(panel, fg_color="transparent", height=26)
        strip.grid(row=4, column=0, sticky="ew", padx=12, pady=(3, 5))
        strip.grid_columnconfigure(0, weight=1)
        self._status_path = theme.caption(strip, "", color=theme.TEXT_3)
        self._status_path.grid(row=0, column=0, sticky="w")
        self._status_info = theme.caption(strip, "", color=theme.TEXT_3, anchor="e")
        self._status_info.grid(row=0, column=1, sticky="e")

    def _build_terminal_panel(self) -> None:
        panel = theme.card(self._stack, fg_color=theme.INSET)
        self._stack.add(panel, minsize=110, height=round(250 * theme.widget_scale(self)),
                        stretch="never")
        panel.grid_rowconfigure(1, weight=1)
        panel.grid_columnconfigure(0, weight=1)

        header = ctk.CTkFrame(panel, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=(14, 8), pady=(6, 2))
        header.grid_columnconfigure(1, weight=1)
        theme.overline(header, "Terminal").grid(row=0, column=0, sticky="w", padx=(0, 10))
        self._terminal_tabs = _Tabs(header, on_select=self._activate_terminal_key,
                                    on_close=self._close_terminal_key)
        self._terminal_tabs.grid(row=0, column=1, sticky="w")
        self._terminal_buttons = []
        for column, (glyph, tip, command) in enumerate((
            ("add", "New terminal  (Ctrl+Shift+`)", self.new_terminal),
            ("delete", "Close this terminal", lambda: self._close_terminal(self._active_terminal)),
        ), start=2):
            button = theme.icon_button(header, glyph, command, size=24)
            button.grid(row=0, column=column, padx=(2, 0))
            theme.Tooltip(button, tip)
            self._terminal_buttons.append(button)

        self._terminal_area = tk.Frame(panel, bg=theme.INSET, bd=0, highlightthickness=0)
        self._terminal_area.grid(row=1, column=0, sticky="nsew", padx=(4, 2), pady=(0, 6))
        self._terminal_area.grid_rowconfigure(0, weight=1)
        self._terminal_area.grid_columnconfigure(0, weight=1)
        self._terminal_hint = ctk.CTkFrame(self._terminal_area, fg_color="transparent")
        box = ctk.CTkFrame(self._terminal_hint, fg_color="transparent")
        box.place(relx=0.5, rely=0.5, anchor="center")
        self._terminal_hint_text = theme.caption(box, "", role="small", anchor="center")
        self._terminal_hint_text.pack()
        self._terminal_hint_button = theme.button(box, "New terminal", self.new_terminal,
                                                  variant="secondary", size="sm")

    # ── Session ─────────────────────────────────────────────────────────────

    @property
    def attached(self) -> bool:
        return self._ssh is not None

    def attach(self, ssh: SSHClient, host_name: str) -> None:
        """Start working on ``ssh``'s host, from its home directory."""
        self._session += 1
        self._ssh = ssh
        self._host_name = host_name
        self._update_explorer_state()
        self._show_editor_state()
        self._show_terminal_state()

        def found(home: str) -> None:
            self._home = home
            self._set_root(home)

        self._run(ssh.home_dir, found)
        if self._shown:
            self.new_terminal()

    def detach(self) -> None:
        """The session is gone: close every terminal and file, saved or not."""
        self._session += 1
        self._ssh = None
        for terminal in list(self._terminals):
            terminal.destroy()
        self._terminals.clear()
        self._terminal_names.clear()
        self._active_terminal = None
        for document in self._documents.values():
            if document.editor is not None:
                document.editor.destroy()
        self._documents.clear()
        self._active_path = ""
        self._hide_find()
        self._tree.clear()
        self._location.delete(0, "end")
        self._update_explorer_state()
        self._show_editor_state()
        self._show_terminal_state()

    def shown(self) -> None:
        """The workspace has come into view: give it a terminal if it has none."""
        self._shown = True
        if self.attached and not self._terminals:
            self.new_terminal()

    def hidden(self) -> None:
        self._shown = False

    def unsaved(self) -> list[str]:
        """Names of open files with changes that have not been saved."""
        return [remote_files.basename(document.path) for document in self._documents.values()
                if document.editor is not None and document.editor.modified]

    def confirm_discard(self, action: str) -> bool:
        """Whether it is all right to ``action`` (e.g. "disconnect") — asking
        first if that would throw away unsaved edits."""
        names = self.unsaved()
        if not names:
            return True
        listed = ", ".join(names[:4]) + ("…" if len(names) > 4 else "")
        return dialogs.askyesno(
            "Discard unsaved changes?",
            f"{listed} {'has' if len(names) == 1 else 'have'} changes that are not saved. "
            f"If you {action} now they are lost.",
            parent=self, confirm="Discard changes", tone="danger",
        )

    def _run(self, task: Callable[[], object], done: Callable[..., None],
             dropped: Optional[Callable[..., None]] = None) -> None:
        """Do ``task`` on a worker thread, then ``done(result)`` on the UI thread
        — unless the session ended in between, when ``dropped(result)`` gets
        the chance to release whatever the task acquired.

        Results come back through a queue this thread polls while work is
        outstanding: Tk is not safe to call from a worker, not even ``after``.
        """
        session = self._session
        self._outstanding += 1
        theme.run_in_thread(lambda: self._results.put((session, done, dropped, task())))
        if self._poll_job is None:
            self._poll_job = self.after(_POLL_MS, self._poll)

    def _poll(self) -> None:
        self._poll_job = None
        while True:
            try:
                session, done, dropped, result = self._results.get_nowait()
            except queue.Empty:
                break
            self._outstanding -= 1
            if session == self._session:
                done(result)
            elif dropped is not None:
                dropped(result)
        if self._outstanding > 0 and self._poll_job is None:
            self._poll_job = self.after(_POLL_MS, self._poll)

    def destroy(self) -> None:
        if self._poll_job is not None:
            self.after_cancel(self._poll_job)
            self._poll_job = None
        super().destroy()

    def _toast(self, message: str, tone: str = "success", detail: str = "") -> None:
        dialogs.toast(self.winfo_toplevel(), message, tone, detail=detail)

    # ── Explorer ────────────────────────────────────────────────────────────

    def _update_explorer_state(self) -> None:
        state = "normal" if self.attached else "disabled"
        for button in self._explorer_buttons:
            button.configure(state=state)
        self._location.configure(state=state)
        if self.attached:
            self._explorer_hint.place_forget()
        else:
            self._explorer_hint.place(x=16, y=92)

    def _list_dir(self, path: str, done) -> None:
        ssh = self._ssh
        if ssh is None:
            done(None, "Not connected.")
            return
        self._run(lambda: ssh.list_dir(path), lambda result: done(*result))

    def _set_root(self, path: str) -> None:
        self._tree.set_root(path)
        self._location.delete(0, "end")
        self._location.insert(0, path)

    def _go_up(self) -> None:
        if self._tree.root:
            self._set_root(remote_files.parent(self._tree.root))

    def _go_to(self, text: str) -> None:
        """Make the folder typed into the location field the tree's root."""
        ssh = self._ssh
        text = text.strip()
        if ssh is None or not text:
            return
        if text == "~" or text.startswith("~/"):
            text = self._home + text[1:]
        path = remote_files.normalize(text)

        def checked(found: bool) -> None:
            if found:
                self._set_root(path)
                self._tree.canvas.focus_set()
            else:
                self._toast("No such folder", "warning", detail=path)

        self._run(lambda: ssh.is_dir(path), checked)

    def _target_folder(self, entry: Optional[RemoteEntry] = None) -> str:
        """Where a new item goes: the given or selected folder, or the folder
        holding the selected file, or the top of the tree."""
        entry = entry or self._tree.selected
        if entry is None:
            return self._tree.root
        return entry.path if entry.is_dir else remote_files.parent(entry.path)

    def _tree_menu(self, entry: Optional[RemoteEntry], event) -> None:
        if not self.attached:
            return
        folder = self._target_folder(entry)
        items: list = []
        if entry is not None and not entry.is_dir:
            items += [("Open", lambda: self._open_entry(entry)),
                      ("Download…", lambda: self._download(entry)), None]
        items += [
            ("New file…", lambda: self._new_item(folder=False, where=folder)),
            ("New folder…", lambda: self._new_item(folder=True, where=folder)),
            ("Upload files here…", lambda: self._upload(folder)),
            ("Open terminal here", lambda: self.new_terminal(folder)),
            None,
        ]
        if entry is not None:
            items += [("Copy path", lambda: self._copy(entry.path)),
                      ("Rename…", lambda: self._rename(entry)),
                      None,
                      ("Delete…", lambda: self._delete(entry))]
        else:
            items += [("Copy path", lambda: self._copy(folder)),
                      ("Refresh", lambda: self._tree.refresh())]
        if self._menu is not None:
            self._menu.destroy()
        self._menu = _context_menu(self, items)
        try:
            self._menu.tk_popup(event.x_root, event.y_root)
        finally:
            self._menu.grab_release()

    def _tree_key(self, action: str, entry: RemoteEntry) -> None:
        if action == "rename":
            self._rename(entry)
        elif action == "delete":
            self._delete(entry)

    def _copy(self, text: str) -> None:
        self.clipboard_clear()
        self.clipboard_append(text)

    def _new_item(self, *, folder: bool, where: str = "") -> None:
        ssh = self._ssh
        if ssh is None:
            return
        where = where or self._target_folder()
        kind = "folder" if folder else "file"
        name = dialogs.asktext(
            f"New {kind}", f"In {where}", parent=self, confirm=f"Create {kind}",
            placeholder="notes" if folder else "compose.yaml",
            validate=remote_files.name_error,
        )
        if not name:
            return
        path = remote_files.join(where, name)

        def created(result: tuple[bool, str]) -> None:
            ok, error = result
            if not ok:
                self._toast(f"Could not create {name}", "error", detail=error)
                return
            self._log(f"Created {path}.")
            self._tree.expand(where)
            self._tree.refresh(where)
            self._tree.select(path)
            if not folder:
                self.open_file(path)

        self._run(lambda: ssh.make_dir(path) if folder else ssh.create_file(path), created)

    def _rename(self, entry: RemoteEntry) -> None:
        ssh = self._ssh
        if ssh is None:
            return
        name = dialogs.asktext(
            "Rename", f"A new name for {entry.name}.", parent=self, initial=entry.name,
            confirm="Rename", validate=remote_files.name_error,
        )
        if not name or name == entry.name:
            return
        folder = remote_files.parent(entry.path)
        new = remote_files.join(folder, name)

        def renamed(result: tuple[bool, str]) -> None:
            ok, error = result
            if not ok:
                self._toast(f"Could not rename {entry.name}", "error", detail=error)
                return
            self._log(f"Renamed {entry.path} to {name}.")
            self._documents = {remote_files.rebase(path, entry.path, new): document
                               for path, document in self._documents.items()}
            for path, document in self._documents.items():
                document.path = path
            self._active_path = remote_files.rebase(self._active_path, entry.path, new)
            self._tree.renamed(entry.path, new)
            self._tree.refresh(folder)
            self._refresh_tabs()

        self._run(lambda: ssh.rename(entry.path, new), renamed)

    def _delete(self, entry: RemoteEntry) -> None:
        ssh = self._ssh
        if ssh is None:
            return
        what = (f"The folder {entry.name} and everything in it" if entry.is_dir
                else entry.name)
        if not dialogs.askyesno(
            "Delete permanently?",
            f"{what} will be deleted from {self._host_name}. This cannot be undone.\n\n"
            f"{entry.path}",
            parent=self, confirm="Delete", tone="danger",
        ):
            return

        def deleted(result: tuple[bool, str]) -> None:
            ok, error = result
            if not ok:
                self._toast(f"Could not delete {entry.name}", "error", detail=error)
                return
            self._log(f"Deleted {entry.path}.", "warn")
            for path in [p for p in self._documents if remote_files.is_within(p, entry.path)]:
                self._drop_document(path)
            self._tree.select("")
            self._tree.refresh(remote_files.parent(entry.path))

        self._run(lambda: ssh.remove(entry.path), deleted)

    def _download(self, entry: RemoteEntry) -> None:
        ssh = self._ssh
        if ssh is None:
            return
        local = filedialog.asksaveasfilename(parent=self, initialfile=entry.name,
                                             title=f"Download {entry.name}")
        if not local:
            return

        def downloaded(result: tuple[bool, str]) -> None:
            ok, error = result
            if ok:
                self._log(f"Downloaded {entry.path} to {local}.")
                self._toast(f"Downloaded {entry.name}", detail=local)
            else:
                self._toast(f"Could not download {entry.name}", "error", detail=error)

        self._run(lambda: ssh.download(entry.path, local), downloaded)

    def _upload(self, where: str = "") -> None:
        ssh = self._ssh
        if ssh is None:
            return
        where = where or self._target_folder()
        chosen = filedialog.askopenfilenames(parent=self, title=f"Upload to {where}")
        if not chosen:
            return
        files = [(local, os.path.basename(local)) for local in chosen]

        def listed(result: tuple[Optional[list[RemoteEntry]], str]) -> None:
            existing = {entry.name for entry in result[0] or []}
            clashes = [name for _local, name in files if name in existing]
            if clashes and not dialogs.askyesno(
                "Replace existing files?",
                f"{where} already has {', '.join(clashes[:5])}"
                f"{'…' if len(clashes) > 5 else ''}. Uploading replaces "
                f"{'it' if len(clashes) == 1 else 'them'}.",
                parent=self, confirm="Replace", tone="danger",
            ):
                return
            self._run(send, sent)

        def send() -> list[tuple[str, str]]:
            failures = []
            for local, name in files:
                ok, error = ssh.upload(local, remote_files.join(where, name))
                if not ok:
                    failures.append((name, error))
            return failures

        def sent(failures: list[tuple[str, str]]) -> None:
            done = len(files) - len(failures)
            if done:
                self._log(f"Uploaded {done} file{'' if done == 1 else 's'} to {where}.")
            if failures:
                name, error = failures[0]
                self._toast(f"Could not upload {name}", "error", detail=error)
            else:
                self._toast(f"Uploaded {done} file{'' if done == 1 else 's'}", detail=where)
            self._tree.expand(where)
            self._tree.refresh(where)

        self._run(lambda: ssh.list_dir(where), listed)

    # ── Editor ──────────────────────────────────────────────────────────────

    def _open_entry(self, entry: RemoteEntry) -> None:
        self.open_file(entry.path)

    def open_file(self, path: str) -> None:
        """Open ``path`` in a tab, or switch to it if it is already open."""
        ssh = self._ssh
        if ssh is None:
            return
        if path in self._documents:
            self._activate(path)
            return
        self._documents[path] = _Document(path)
        self._activate(path)

        def loaded(result: tuple[Optional[bytes], str]) -> None:
            data, error = result
            document = self._documents.get(path)
            if document is None:
                return  # Closed while it was loading.
            name = remote_files.basename(path)
            if data is None:
                self._drop_document(path)
                if error.startswith("too large"):
                    self._toast(f"{name} is too large to edit", "warning",
                                detail="Right-click it and choose Download instead.")
                else:
                    self._toast(f"Could not open {name}", "error", detail=error)
                return
            if remote_files.looks_binary(data):
                self._drop_document(path)
                self._toast(f"{name} is not a text file", "warning",
                            detail="Right-click it and choose Download instead.")
                return
            text = data.decode("utf-8", "replace")
            document.crlf = "\r\n" in text
            editor = CodeEditor(self._editor_area, on_change=self._on_edit,
                                corner_radius=0, border_width=0)
            editor.set_syntax(remote_files.file_kind(name) in _HIGHLIGHTED)
            editor.set_text(text.replace("\r\n", "\n"))
            for sequence, handler in (
                ("<Control-s>", self.save), ("<Control-S>", self.save),
                ("<Control-w>", lambda: self.close_document(self._active_path)),
                ("<Control-W>", lambda: self.close_document(self._active_path)),
                ("<Control-f>", self._show_find), ("<Control-F>", self._show_find),
                ("<Escape>", self._hide_find),
            ):
                editor.text.bind(sequence, lambda _e, run=handler: (run(), "break")[1])
            document.editor = editor
            if self._active_path == path:
                self._activate(path)

        self._run(lambda: ssh.read_file(path, remote_files.MAX_EDIT_BYTES), loaded)

    def _current_editor(self) -> Optional[CodeEditor]:
        document = self._documents.get(self._active_path)
        return document.editor if document else None

    def _activate(self, path: str) -> None:
        """Bring ``path``'s tab to the front."""
        if path not in self._documents:
            return
        self._active_path = path
        self._show_editor_state()
        editor = self._documents[path].editor
        if editor is not None:
            editor.text.focus_set()

    def _show_editor_state(self) -> None:
        """Show the active document — or, with none, why the editor is empty."""
        for document in self._documents.values():
            if document.editor is not None:
                document.editor.grid_remove()
        self._placeholder.grid_remove()
        document = self._documents.get(self._active_path)
        if document is not None and document.editor is not None:
            document.editor.grid(row=0, column=0, sticky="nsew")
        else:
            if document is not None:
                title, text = "Opening…", remote_files.basename(document.path)
            elif self.attached:
                title = "No file open"
                text = ("Choose a file in the explorer to edit it.\n"
                        "Ctrl+S save   ·   Ctrl+F find   ·   Ctrl+W close   ·   Ctrl+` terminal")
            else:
                title, text = "Not connected", "Connect to a host to browse and edit its files."
            self._placeholder_title.configure(text=title)
            self._placeholder_text.configure(text=text)
            self._placeholder.grid(row=0, column=0, sticky="nsew")
        self._refresh_tabs()
        self._update_status()

    def _refresh_tabs(self) -> None:
        self._tabs.show(
            [(path, remote_files.basename(path),
              document.editor is not None and document.editor.modified, path)
             for path, document in self._documents.items()],
            self._active_path,
        )
        self._tab_state = self._tab_snapshot()

    def _tab_snapshot(self) -> tuple:
        return tuple((path, document.editor is not None and document.editor.modified)
                     for path, document in self._documents.items()), self._active_path

    def _on_edit(self) -> None:
        """The active editor changed: text, cursor or scroll position."""
        if self._tab_snapshot() != self._tab_state:
            self._refresh_tabs()  # Only when a tab's "modified" dot must change.
        self._update_status()

    def _update_status(self) -> None:
        document = self._documents.get(self._active_path)
        if document is None or document.editor is None:
            self._status_path.configure(text="")
            self._status_info.configure(text="")
            return
        editor = document.editor
        line, column = editor.cursor_position()
        kind = remote_files.file_kind(remote_files.basename(document.path))
        state = "Saving…" if document.saving else "Modified" if editor.modified else "Saved"
        self._status_path.configure(text=theme.fit_text(document.path, 70, len))
        self._status_info.configure(text="   ·   ".join((
            state, f"Ln {line}, Col {column}", _LANGUAGES.get(kind, "Plain text"),
            "CRLF" if document.crlf else "LF", "UTF-8")))

    def save(self) -> None:
        """Write the active file back to the host."""
        ssh = self._ssh
        document = self._documents.get(self._active_path)
        if ssh is None or document is None or document.editor is None or document.saving:
            return
        path, editor = document.path, document.editor
        text = editor.get_text()
        content = text.replace("\n", "\r\n") if document.crlf else text
        document.saving = True
        self._update_status()

        def saved(result: tuple[bool, str]) -> None:
            ok, detail = result
            current = self._documents.get(path)
            if current is not None:
                current.saving = False
            name = remote_files.basename(path)
            if not ok:
                self._toast(f"Could not save {name}", "error", detail=detail)
            else:
                self._log(f"Saved {path}.", "success")
                if current is not None and current.editor is editor and editor.get_text() == text:
                    editor.mark_clean()
            self._refresh_tabs()
            self._update_status()

        self._run(lambda: ssh.write_text(path, content, backup=False), saved)

    def close_document(self, path: str) -> None:
        """Close a tab, asking first if it has unsaved changes."""
        document = self._documents.get(path)
        if document is None:
            return
        if document.editor is not None and document.editor.modified and not dialogs.askyesno(
            "Close without saving?",
            f"{remote_files.basename(path)} has changes that are not saved.",
            parent=self, confirm="Discard changes", tone="danger",
        ):
            return
        self._drop_document(path)

    def _drop_document(self, path: str) -> None:
        document = self._documents.pop(path, None)
        if document is None:
            return
        if document.editor is not None:
            document.editor.destroy()
        if self._active_path == path:
            self._hide_find()
            self._active_path = next(reversed(self._documents), "")
        self._show_editor_state()
        editor = self._current_editor()
        if editor is not None:
            editor.text.focus_set()

    def _show_find(self) -> None:
        if self._current_editor() is not None:
            self._find_bar.grid(row=1, column=0, sticky="ew", padx=8, pady=(0, 6))
            self._find_bar.focus_entry()

    def _hide_find(self) -> None:
        self._find_bar.grid_remove()
        editor = self._current_editor()
        if editor is not None:
            editor.clear_matches()
            editor.text.focus_set()

    # ── Terminals ───────────────────────────────────────────────────────────

    def new_terminal(self, folder: str = "") -> None:
        """Open another terminal — in ``folder``, when given one."""
        ssh = self._ssh
        if ssh is None:
            return
        self._terminal_count += 1
        made: list[TerminalView] = []
        terminal = TerminalView(self._terminal_area,
                                on_title=lambda _title: self._refresh_terminal_tabs(),
                                on_exit=lambda: self._close_terminal(made[0]))
        made.append(terminal)
        self._terminals.append(terminal)
        self._terminal_names[terminal] = f"Terminal {self._terminal_count}"
        self._activate_terminal(terminal)

        def start() -> None:
            # Laid out by now, so the shell starts at the size it will be shown.
            screen = terminal.screen
            self._run(lambda: ssh.open_shell(screen.cols, screen.rows), opened,
                      dropped=lambda result: result[0] is not None and result[0].close())

        def opened(result) -> None:
            channel, error = result
            if terminal not in self._terminals:
                if channel is not None:
                    channel.close()
                return
            if channel is None:
                self._close_terminal(terminal)
                self._toast("Could not open a terminal", "error", detail=error)
                return
            terminal.attach(channel)
            if folder:
                terminal.send(f" cd -- {shlex.quote(folder)}\r")

        self.after(120, start)

    def focus_terminal(self) -> None:
        """Put the keyboard in the active terminal, opening one if need be."""
        if self._active_terminal is not None:
            self._active_terminal.focus_terminal()
        elif self.attached:
            self.new_terminal()

    def _terminal_key(self, terminal: TerminalView) -> str:
        return str(id(terminal))

    def _terminal_by_key(self, key: str) -> Optional[TerminalView]:
        return next((t for t in self._terminals if self._terminal_key(t) == key), None)

    def _activate_terminal_key(self, key: str) -> None:
        terminal = self._terminal_by_key(key)
        if terminal is not None:
            self._activate_terminal(terminal)

    def _close_terminal_key(self, key: str) -> None:
        self._close_terminal(self._terminal_by_key(key))

    def _activate_terminal(self, terminal: TerminalView) -> None:
        self._active_terminal = terminal
        self._show_terminal_state()
        terminal.focus_terminal()

    def _close_terminal(self, terminal: Optional[TerminalView]) -> None:
        if terminal is None or terminal not in self._terminals:
            return
        index = self._terminals.index(terminal)
        self._terminals.remove(terminal)
        self._terminal_names.pop(terminal, None)
        terminal.destroy()
        if self._active_terminal is terminal:
            remaining = self._terminals
            self._active_terminal = remaining[min(index, len(remaining) - 1)] if remaining else None
        self._show_terminal_state()
        if self._active_terminal is not None:
            self._active_terminal.focus_terminal()

    def _show_terminal_state(self) -> None:
        for terminal in self._terminals:
            terminal.grid_remove()
        self._terminal_hint.grid_remove()
        if self._active_terminal is not None:
            self._active_terminal.grid(row=0, column=0, sticky="nsew")
        else:
            self._terminal_hint_text.configure(
                text="No terminal open." if self.attached
                else "Connect to a host to open a terminal on it.")
            if self.attached:
                self._terminal_hint_button.pack(pady=(10, 0))
            else:
                self._terminal_hint_button.pack_forget()
            self._terminal_hint.grid(row=0, column=0, sticky="nsew")
        state = "normal" if self.attached else "disabled"
        for button in self._terminal_buttons:
            button.configure(state=state)
        self._refresh_terminal_tabs()

    def _refresh_terminal_tabs(self) -> None:
        active = self._terminal_key(self._active_terminal) if self._active_terminal else ""
        self._terminal_tabs.show(
            [(self._terminal_key(terminal), self._terminal_names.get(terminal, "Terminal"),
              False, terminal.title)
             for terminal in self._terminals],
            active,
        )
