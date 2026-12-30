"""The dialog that creates a group or edits one: its name, icon and colour."""

import tkinter as tk
from typing import Callable, Optional

import customtkinter as ctk

from gui import theme
from gui.look_picker import LookPicker
from models.groups import MAX_NAME, Group


class GroupDialog(ctk.CTkToplevel):
    """Collects a group's name and look.

    On save :attr:`result` is ``{"name", "icon", "color"}``; it stays ``None``
    if the user backed out. ``validate`` returns what is wrong with a name, or
    ``""``. The dialog changes nothing itself.
    """

    def __init__(self, parent, *, group: Optional[Group] = None, about: str = "",
                 members: int = 0, validate: Optional[Callable[[str], str]] = None):
        owner = parent.winfo_toplevel()
        super().__init__(owner)
        self.result: Optional[dict] = None
        self._validate = validate
        self._members = members
        self.title("Edit group" if group else "New group")
        self.resizable(False, False)
        self.transient(owner)
        self.grid_columnconfigure(0, weight=1)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=0, column=0, sticky="nsew", padx=24, pady=(22, 0))
        body.grid_columnconfigure(0, weight=1)
        theme.heading(body, "Edit group" if group else "New group", role="title").grid(
            row=0, column=0, sticky="w")
        if about:
            theme.caption(body, about, role="body", color=theme.TEXT_2, wraplength=400,
                          justify="left").grid(row=1, column=0, sticky="w", pady=(4, 0))

        # The header as the sidebar will draw it, following every change below.
        preview = ctk.CTkFrame(body, fg_color=theme.SIDEBAR, corner_radius=10,
                               border_width=1, border_color=theme.BORDER, height=48)
        preview.grid(row=2, column=0, sticky="ew", pady=(16, 0))
        preview.grid_propagate(False)
        preview.grid_columnconfigure(2, weight=1)
        preview.grid_rowconfigure(0, weight=1)
        icons = ctk.CTkFont(family=theme.ICON_FAMILY or theme.UI_FAMILY, size=10)
        ctk.CTkLabel(preview, text=theme.icon("expanded"), font=icons, width=12,
                     text_color=theme.TEXT_3).grid(row=0, column=0, padx=(14, 8))
        self._preview_icon = ctk.CTkLabel(
            preview, text="", width=16,
            font=ctk.CTkFont(family=theme.ICON_FAMILY or theme.UI_FAMILY, size=13))
        self._preview_icon.grid(row=0, column=1, padx=(0, 10))
        self._preview_name = ctk.CTkLabel(preview, text="", anchor="w",
                                          font=theme.font("small_strong"))
        self._preview_name.grid(row=0, column=2, sticky="ew")
        self._preview_count = ctk.CTkLabel(preview, text=str(members), height=18, width=24,
                                           corner_radius=9, font=theme.font("caption"))
        self._preview_count.grid(row=0, column=3, padx=(8, 12))

        theme.text(body, "Name", "small_strong", theme.TEXT_2).grid(
            row=3, column=0, sticky="w", pady=(16, 4))
        self._name_var = tk.StringVar(value=group.name if group else "")
        self._entry = ctk.CTkEntry(body, height=36, font=theme.font("body"),
                                   textvariable=self._name_var,
                                   placeholder_text="Production, Home lab, Client name…")
        self._entry.grid(row=4, column=0, sticky="ew")
        # Always laid out, so a validation message does not resize the window.
        self._error = theme.caption(body, "", color=theme.DANGER)
        self._error.grid(row=5, column=0, sticky="w", pady=(6, 0))

        theme.text(body, "Icon and colour", "small_strong", theme.TEXT_2).grid(
            row=6, column=0, sticky="w", pady=(6, 6))
        self._look = LookPicker(
            body, icons=theme.GROUP_ICONS, glyph=theme.group_icon,
            icon=group.icon if group else "", color=group.color if group else "",
            no_color="No colour", on_change=self._show_preview)
        self._look.grid(row=7, column=0, sticky="w")
        theme.caption(
            body, "Hosts in the group take its colour unless they have one of their own.",
        ).grid(row=8, column=0, sticky="w", pady=(10, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.grid(row=1, column=0, sticky="e", padx=24, pady=(18, 22))
        theme.button(buttons, "Cancel", self._close, variant="ghost").pack(
            side="left", padx=(0, 8))
        theme.button(buttons, "Save changes" if group else "Create group", self._accept,
                     variant="primary").pack(side="left")

        self._name_var.trace_add("write", lambda *_: self._show_preview())
        self._show_preview()
        self.bind("<Return>", lambda _event: self._accept())
        self.bind("<Escape>", lambda _event: self._close())
        self.protocol("WM_DELETE_WINDOW", self._close)

        self.update_idletasks()
        scale = max(theme.widget_scale(self), 1)
        theme.present(self, owner, (480, int(self.winfo_reqheight() / scale)),
                      focus=self._focus)
        self.grab_set()

    def _focus(self) -> None:
        self._entry.focus_set()
        self._entry.select_range(0, "end")

    def _show_preview(self) -> None:
        color = self._look.color
        name = " ".join(self._name_var.get().split())[:MAX_NAME]
        self._preview_icon.configure(text=theme.group_icon(self._look.icon),
                                     text_color=color or theme.TEXT_3)
        self._preview_name.configure(text=name or "Group name",
                                     text_color=theme.TEXT_2 if name else theme.TEXT_3)
        self._preview_count.configure(
            text_color=color or theme.TEXT_3,
            fg_color=theme.tint(color, 0.16, theme.SIDEBAR) if color else theme.SIDEBAR)
        if self._error.cget("text"):
            self._error.configure(text="")

    def _accept(self) -> None:
        name = self._name_var.get().strip()
        problem = self._validate(name) if self._validate else ""
        if problem:
            self._error.configure(text=problem)
            return
        self.result = {"name": name, "icon": self._look.icon, "color": self._look.color}
        self._close()

    def _close(self) -> None:
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def ask(parent, **kwargs) -> Optional[dict]:
    """Show the dialog and wait; the chosen values, or ``None`` if cancelled."""
    dialog = GroupDialog(parent, **kwargs)
    try:
        dialog.wait_window()
    except tk.TclError:
        pass
    return dialog.result
