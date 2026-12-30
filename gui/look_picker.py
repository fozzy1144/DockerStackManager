"""Icon and colour pickers, shared by the host and group dialogs."""

from typing import Callable, Optional, Sequence

import customtkinter as ctk

from gui import theme


class LookPicker(ctk.CTkFrame):
    """A grid of icons above a row of colour swatches.

    ``icons`` are the names on offer, the first being the default, and ``glyph``
    turns a name into the character that draws it. :attr:`icon` is ``""`` while
    the default is chosen, so only a real choice is ever saved; :attr:`color` is
    ``""`` for none. ``on_change`` is called after every pick.
    """

    def __init__(self, parent, *, icons: Sequence[str], glyph: Callable[[str], str],
                 icon: str = "", color: str = "", columns: int = 9,
                 no_color: str = "No colour of its own",
                 on_change: Optional[Callable[[], None]] = None):
        super().__init__(parent, fg_color="transparent")
        self._icons = tuple(icons)
        self.icon = icon if icon in self._icons[1:] else ""
        self.color = color
        self._on_change = on_change

        grid = ctk.CTkFrame(self, fg_color="transparent")
        grid.pack(anchor="w")
        face = ctk.CTkFont(family=theme.ICON_FAMILY or theme.UI_FAMILY, size=14)
        self._icon_buttons: dict[str, ctk.CTkButton] = {}
        for index, name in enumerate(self._icons):
            button = ctk.CTkButton(
                grid, text=glyph(name), font=face, width=32, height=32,
                corner_radius=8, border_width=1,
                command=lambda chosen=name: self._pick(icon=chosen))
            button.grid(row=index // columns, column=index % columns, padx=(0, 6), pady=(0, 6))
            theme.Tooltip(button, name.capitalize())
            self._icon_buttons[name] = button

        swatches = ctk.CTkFrame(self, fg_color="transparent")
        swatches.pack(anchor="w", pady=(4, 0))
        self._color_buttons: dict[str, ctk.CTkButton] = {}
        for index, value in enumerate(("",) + theme.HOST_COLORS):
            button = ctk.CTkButton(
                swatches, text="", width=22, height=22, corner_radius=11, border_width=2,
                fg_color=value or theme.SURFACE_3, hover_color=value or theme.SURFACE_3,
                command=lambda chosen=value: self._pick(color=chosen))
            button.grid(row=0, column=index, padx=(0, 8))
            if not value:
                theme.Tooltip(button, no_color)
            self._color_buttons[value] = button
        self._show()

    def _pick(self, icon: Optional[str] = None, color: Optional[str] = None) -> None:
        if icon is not None:
            self.icon = "" if icon == self._icons[0] else icon
        if color is not None:
            self.color = color
        self._show()
        if self._on_change is not None:
            self._on_change()

    def _show(self) -> None:
        """Mark the chosen icon and swatch; the icon wears the chosen colour."""
        shown = self.icon or self._icons[0]
        accent = self.color or theme.TEXT
        for name, button in self._icon_buttons.items():
            chosen = name == shown
            fill = theme.tint(accent, 0.18, theme.BG) if chosen else theme.SURFACE
            button.configure(
                fg_color=fill, hover_color=fill if chosen else theme.SURFACE_2,
                text_color=accent if chosen else theme.TEXT_3,
                border_color=theme.tint(accent, 0.55, theme.BG) if chosen else theme.BORDER)
        for value, button in self._color_buttons.items():
            button.configure(border_color=theme.TEXT if value == self.color else theme.BG)
