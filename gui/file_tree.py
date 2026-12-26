"""The file browser's tree: a remote directory, expanded a folder at a time.

Drawn on a canvas like the host list, and for the same reason — no tearing —
but simpler: every row is the same height, so only the rows in view are ever
drawn, and a directory of ten thousand files costs no more to show than one of
ten. Folders load when first opened; the tree asks its owner for a listing and
is handed the answer later, so a slow host never blocks the window.
"""

import tkinter as tk
from dataclasses import dataclass, field
from typing import Callable, Optional

import customtkinter as ctk

from core.remote_files import RemoteEntry, basename, file_kind, is_within, normalize
from gui import theme

Listing = Callable[[Optional[list[RemoteEntry]], str], None]
Loader = Callable[[str, Listing], None]
"""``load(path, done)``: fetch a directory off the UI thread, then call
``done(entries, error)`` on it."""

_ROW = 26
_INDENT = 14
_LEFT = 10
_SELECTED = theme.tint(theme.ACCENT, 0.22, theme.SIDEBAR)
_SELECTED_IDLE = theme.SURFACE_2
_HOVER = theme.tint(theme.SURFACE_3, 0.55, theme.SIDEBAR)

#: kind -> (icon name, colour)
_ICONS = {
    "folder": ("folder", "#8FA6FF"),
    "yaml": ("code", "#C792EA"),
    "json": ("code", "#F5B946"),
    "script": ("code", "#3DD68C"),
    "docker": ("code", "#5B9BFF"),
    "env": ("setting", "#F5B946"),
    "config": ("setting", theme.TEXT_2),
    "image": ("picture", "#56C8D8"),
    "key": ("lock", "#F59746"),
}
_DEFAULT_ICON = ("page", theme.TEXT_3)
_GUIDE = theme.tint(theme.TEXT_3, 0.22, theme.SIDEBAR)


def icon_for(name: str) -> tuple[str, str]:
    """The icon name and colour for a file called ``name``."""
    return _ICONS.get(file_kind(name), _DEFAULT_ICON)


@dataclass(slots=True)
class _Node:
    entry: RemoteEntry
    depth: int
    children: Optional[list["_Node"]] = None
    """``None`` until the folder has been listed."""
    loading: bool = False
    error: str = ""


@dataclass(slots=True)
class _Row:
    """One line of the tree as shown: a file or folder, or a note under a folder."""

    node: Optional[_Node]
    depth: int
    note: str = ""
    failed: bool = False
    box: tuple = field(default=(0, 0))


class FileTree(tk.Frame):
    """A lazily loaded tree of remote files.

    ``on_open`` is called with a file that was clicked; ``on_menu`` with the
    entry (or ``None`` for empty space) and the event of a right-click;
    ``on_key`` with ``"rename"`` or ``"delete"`` and the selected entry.
    """

    def __init__(self, parent, *, load: Loader,
                 on_open: Callable[[RemoteEntry], None],
                 on_menu: Optional[Callable[[Optional[RemoteEntry], tk.Event], None]] = None,
                 on_key: Optional[Callable[[str, RemoteEntry], None]] = None):
        super().__init__(parent, bg=theme.SIDEBAR, bd=0, highlightthickness=0)
        self._load = load
        self._on_open = on_open
        self._on_menu = on_menu
        self._on_key = on_key

        self._root: Optional[_Node] = None
        self._expanded: set[str] = set()
        self._rows: list[_Row] = []
        self._selected = ""
        self._hover = -1
        self._offset = 0
        self._scale = 1.0
        self._generation = 0
        """Bumped by :meth:`set_root`, so listings for an old root are dropped."""

        self.grid_rowconfigure(0, weight=1)
        self.grid_columnconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, bg=theme.SIDEBAR, highlightthickness=0, bd=0,
                                width=1, height=1, takefocus=1)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self._scrollbar = ctk.CTkScrollbar(
            self, command=self._on_scrollbar, fg_color=theme.SIDEBAR, width=12,
            button_color=theme.SURFACE_3, button_hover_color=theme.BORDER_STRONG)
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=2)
        self._scrollbar.grid_remove()

        canvas = self.canvas
        canvas.bind("<Configure>", lambda _e: self._draw())
        canvas.bind("<MouseWheel>", self._on_wheel)
        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", lambda _e: self._set_hover(-1))
        canvas.bind("<ButtonPress-1>", self._on_click)
        canvas.bind("<Button-3>", self._on_right_click)
        canvas.bind("<FocusIn>", lambda _e: self._draw())
        canvas.bind("<FocusOut>", lambda _e: self._draw())
        for key, handler in (("<Up>", lambda: self._step(-1)), ("<Down>", lambda: self._step(1)),
                             ("<Left>", self._key_left), ("<Right>", self._key_right),
                             ("<Return>", self._key_enter),
                             ("<F2>", lambda: self._key_action("rename")),
                             ("<Delete>", lambda: self._key_action("delete"))):
            canvas.bind(key, lambda _e, run=handler: (run(), "break")[1])

    # ── Public API ──────────────────────────────────────────────────────────

    @property
    def root(self) -> str:
        return self._root.entry.path if self._root else ""

    @property
    def selected(self) -> Optional[RemoteEntry]:
        node = self._find(self._selected)
        return node.entry if node is not None and node is not self._root else None

    def set_root(self, path: str) -> None:
        """Show ``path`` as the top of the tree, forgetting what was open."""
        path = normalize(path)
        self._generation += 1
        self._root = _Node(RemoteEntry(basename(path), path, is_dir=True), depth=-1)
        self._expanded = {path}
        self._selected = ""
        self._offset = 0
        self._fetch(self._root)
        self._rebuild()

    def clear(self) -> None:
        """Show nothing: there is no session to browse."""
        self._generation += 1
        self._root = None
        self._rows, self._selected = [], ""
        self._draw()

    def refresh(self, path: str = "") -> None:
        """Re-list ``path`` (default: everything), keeping open folders open."""
        if self._root is None:
            return
        node = self._find(normalize(path)) if path else self._root
        if node is None or not node.entry.is_dir:
            node = self._root
        if node.entry.path in self._expanded:
            self._fetch(node)
            self._rebuild()

    def select(self, path: str) -> None:
        self._selected = path
        self._draw()

    def expand(self, path: str) -> None:
        """Open the folder at ``path``, if it is in the tree."""
        node = self._find(path)
        if node is not None and node.entry.is_dir and path not in self._expanded:
            self._toggle(node)

    def renamed(self, old: str, new: str) -> None:
        """Carry open-folder and selection state across a rename, then re-list."""
        self._expanded = {new + path[len(old):] if is_within(path, old) else path
                          for path in self._expanded}
        if is_within(self._selected, old):
            self._selected = new + self._selected[len(old):]

    # ── Model ───────────────────────────────────────────────────────────────

    def _find(self, path: str) -> Optional[_Node]:
        node = self._root
        if node is None or not path or not is_within(path, node.entry.path):
            return None
        while node.entry.path != path:
            step = next((child for child in node.children or ()
                         if is_within(path, child.entry.path)), None)
            if step is None:
                return None
            node = step
        return node

    def _fetch(self, node: _Node) -> None:
        """List ``node``'s folder, then any of its subfolders that were open."""
        node.loading = True
        node.error = ""
        generation, path = self._generation, node.entry.path

        def done(entries: Optional[list[RemoteEntry]], error: str) -> None:
            if generation != self._generation or not self.winfo_exists():
                return
            target = self._find(path)
            if target is None:
                return
            target.loading = False
            target.error = error if entries is None else ""
            target.children = [_Node(entry, target.depth + 1) for entry in entries or []]
            for child in target.children:
                if child.entry.is_dir and child.entry.path in self._expanded:
                    self._fetch(child)
            self._rebuild()

        self._load(path, done)

    def _toggle(self, node: _Node) -> None:
        path = node.entry.path
        if path in self._expanded:
            self._expanded.discard(path)
        else:
            self._expanded.add(path)
            if node.children is None and not node.loading:
                self._fetch(node)
        self._rebuild()

    def _rebuild(self) -> None:
        """Flatten the open part of the tree into the rows on show."""
        rows: list[_Row] = []

        def walk(node: _Node) -> None:
            depth = node.depth + 1
            if node.children is None:
                rows.append(_Row(None, depth, "Loading…" if node.loading else ""))
            elif node.error:
                rows.append(_Row(None, depth, node.error, failed=True))
            elif not node.children:
                rows.append(_Row(None, depth, "Empty"))
            for child in node.children or ():
                rows.append(_Row(child, depth))
                if child.entry.is_dir and child.entry.path in self._expanded:
                    walk(child)

        if self._root is not None:
            walk(self._root)
        self._rows = [row for row in rows if row.node is not None or row.note]
        self._draw()

    # ── Drawing ─────────────────────────────────────────────────────────────

    def _px(self, value: float) -> int:
        return round(value * self._scale)

    def _draw(self) -> None:
        canvas = self.canvas
        canvas.delete("all")
        self._scale = theme.widget_scale(self)
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1:
            return
        px = self._px
        row_h = px(_ROW)
        total = len(self._rows) * row_h
        self._offset = max(0, min(self._offset, total - height))
        if total > height:
            self._scrollbar.grid()
            self._scrollbar.set(self._offset / total, (self._offset + height) / total)
        else:
            self._scrollbar.grid_remove()

        focused = canvas.focus_get() is canvas
        name_font = theme.tk_font(self, "small")
        icons = theme.icon_font(self, 11)
        chevrons = theme.icon_font(self, 7)
        first = self._offset // row_h
        last = min(len(self._rows), (self._offset + height) // row_h + 1)
        for index in range(first, last):
            row = self._rows[index]
            top = index * row_h - self._offset
            middle = top + row_h // 2
            x = px(_LEFT) + row.depth * px(_INDENT)
            selected = row.node is not None and row.node.entry.path == self._selected
            if selected:
                canvas.create_rectangle(0, top, width, top + row_h, width=0,
                                        fill=_SELECTED if focused else _SELECTED_IDLE)
            elif row.node is not None and index == self._hover:
                canvas.create_rectangle(0, top, width, top + row_h, width=0, fill=_HOVER)
            # A rule under each open folder's chevron, so depth can be read
            # down the side of a long listing.
            for level in range(row.depth):
                guide = px(_LEFT) + level * px(_INDENT) + px(5)
                canvas.create_line(guide, top, guide, top + row_h, fill=_GUIDE)
            if row.node is None:
                canvas.create_text(x + px(16), middle, anchor="w", font=name_font,
                                   fill=theme.DANGER if row.failed else theme.TEXT_3,
                                   text=theme.fit_text(row.note, width - x - px(24),
                                                       name_font.measure))
                continue
            entry = row.node.entry
            opened = entry.is_dir and entry.path in self._expanded
            if entry.is_dir:
                canvas.create_text(x + px(5), middle, font=chevrons, fill=theme.TEXT_3,
                                   text=theme.icon("expanded" if opened else "collapsed"))
                icon, color = ("folder_open" if opened else "folder"), _ICONS["folder"][1]
            else:
                icon, color = icon_for(entry.name)
            canvas.create_text(x + px(22), middle, font=icons, fill=color, text=theme.icon(icon))
            hidden = entry.name.startswith(".")
            canvas.create_text(
                x + px(34), middle, anchor="w", font=name_font,
                fill=theme.TEXT_3 if hidden else theme.TEXT if entry.is_dir else theme.TEXT_2,
                text=theme.fit_text(entry.name + (" →" if entry.is_link else ""),
                                    width - x - px(42), name_font.measure),
            )

    # ── Pointer ─────────────────────────────────────────────────────────────

    def _row_at(self, y: int) -> int:
        index = (y + self._offset) // self._px(_ROW)
        return index if 0 <= index < len(self._rows) else -1

    def _set_hover(self, index: int) -> None:
        if index != self._hover:
            self._hover = index
            self._draw()

    def _on_motion(self, event) -> None:
        index = self._row_at(event.y)
        self._set_hover(index if index >= 0 and self._rows[index].node is not None else -1)

    def _on_wheel(self, event) -> str:
        self._offset -= round(event.delta / 120 * 3 * self._px(_ROW))
        self._draw()
        return "break"

    def _on_scrollbar(self, action: str, value: str, *_unit) -> None:
        total = len(self._rows) * self._px(_ROW)
        if action == "moveto":
            self._offset = round(float(value) * total)
        else:
            self._offset += int(value) * self._px(_ROW) * 3
        self._draw()

    def _on_click(self, event) -> None:
        self.canvas.focus_set()
        index = self._row_at(event.y)
        if index < 0 or self._rows[index].node is None:
            return
        self._activate(self._rows[index].node)

    def _activate(self, node: _Node) -> None:
        """Click or Enter: a folder opens or closes, a file is opened."""
        self._selected = node.entry.path
        if node.entry.is_dir:
            self._toggle(node)
        else:
            self._draw()
            self._on_open(node.entry)

    def _on_right_click(self, event) -> None:
        self.canvas.focus_set()
        index = self._row_at(event.y)
        node = self._rows[index].node if index >= 0 else None
        if node is not None:
            self._selected = node.entry.path
            self._draw()
        if self._on_menu is not None:
            self._on_menu(node.entry if node is not None else None, event)

    # ── Keyboard ────────────────────────────────────────────────────────────

    def _selected_index(self) -> int:
        return next((index for index, row in enumerate(self._rows)
                     if row.node is not None and row.node.entry.path == self._selected), -1)

    def _select_index(self, index: int) -> None:
        if not (0 <= index < len(self._rows)) or self._rows[index].node is None:
            return
        self._selected = self._rows[index].node.entry.path
        row_h, height = self._px(_ROW), self.canvas.winfo_height()
        if index * row_h < self._offset:
            self._offset = index * row_h
        elif (index + 1) * row_h > self._offset + height:
            self._offset = (index + 1) * row_h - height
        self._draw()

    def _step(self, direction: int) -> None:
        index = self._selected_index() + direction
        while 0 <= index < len(self._rows) and self._rows[index].node is None:
            index += direction
        if self._selected_index() < 0:
            index = next((i for i, row in enumerate(self._rows) if row.node is not None), -1)
        self._select_index(index)

    def _key_left(self) -> None:
        node = self._find(self._selected)
        if node is None:
            return
        if node.entry.is_dir and node.entry.path in self._expanded:
            self._toggle(node)
        else:  # Step out to the folder holding it.
            index = self._selected_index()
            depth = self._rows[index].depth
            while index > 0 and self._rows[index].depth >= depth:
                index -= 1
            if self._rows[index].depth < depth:
                self._select_index(index)

    def _key_right(self) -> None:
        node = self._find(self._selected)
        if node is None or not node.entry.is_dir:
            return
        if node.entry.path not in self._expanded:
            self._toggle(node)
        else:
            self._step(1)

    def _key_enter(self) -> None:
        node = self._find(self._selected)
        if node is not None and node is not self._root:
            self._activate(node)

    def _key_action(self, action: str) -> None:
        entry = self.selected
        if entry is not None and self._on_key is not None:
            self._on_key(action, entry)
