from __future__ import annotations

from html import escape
from typing import Callable

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, Gtk  # noqa: E402


class PanelAdapter:
    """Narrow Gtk.StatusIcon transport for the existing monitor runtime."""

    def __init__(
        self,
        *,
        on_open: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_check_now: Callable[[], None],
        on_open_history: Callable[[], None],
        on_quit: Callable[[], None],
        status_icon_factory: Callable[[], object] | None = None,
        badge_renderer: Callable[[str, str], object] | None = None,
    ) -> None:
        self._on_open_callback = on_open
        self._on_toggle_pause_callback = on_toggle_pause
        self._on_check_now_callback = on_check_now
        self._on_open_history_callback = on_open_history
        self._on_quit_callback = on_quit
        self._icon: object | None = None
        self._menu: Gtk.Menu | None = None
        self._pause_item: Gtk.MenuItem | None = None
        self._badge_key: tuple[str, str] | None = None
        self._badge_renderer = badge_renderer or self._render_badge
        factory = status_icon_factory or Gtk.StatusIcon.new

        try:
            icon = factory()
            icon.connect("activate", self._on_activate)
            icon.connect("popup-menu", self._on_popup_menu)
            self._icon = icon
            self._menu = self._build_menu()
            self._set_badge("—", "#343a46")
            icon.set_tooltip_text("Kp Index — no accepted data yet")
            icon.set_visible(True)
        except Exception:
            self.close()

    @property
    def available(self) -> bool:
        return self._icon is not None

    @property
    def badge_key(self) -> tuple[str, str] | None:
        return self._badge_key

    def is_usable(self) -> bool:
        icon = self._icon
        if icon is None:
            return False
        try:
            if not icon.get_visible():
                return False
            if hasattr(icon, "is_embedded"):
                return bool(icon.is_embedded())
            return True
        except Exception:
            return False

    def _build_menu(self) -> Gtk.Menu:
        menu = Gtk.Menu()
        open_item = Gtk.MenuItem(label="Open Kp Index")
        open_item.connect("activate", self._on_open)
        menu.append(open_item)

        self._pause_item = Gtk.MenuItem(label="Pause Monitoring")
        self._pause_item.connect("activate", self._on_toggle_pause)
        menu.append(self._pause_item)

        check_item = Gtk.MenuItem(label="Check Now")
        check_item.connect("activate", self._on_check_now)
        menu.append(check_item)
        menu.append(Gtk.SeparatorMenuItem())

        history_item = Gtk.MenuItem(label="Kp History Viewer")
        history_item.connect("activate", self._on_open_history)
        menu.append(history_item)
        menu.append(Gtk.SeparatorMenuItem())

        quit_item = Gtk.MenuItem(label="Quit Kp Index")
        quit_item.connect("activate", self._on_quit)
        menu.append(quit_item)
        menu.show_all()
        return menu

    def _on_activate(self, *_args) -> None:
        self._on_open_callback()

    def _on_open(self, *_args) -> None:
        self._on_open_callback()

    def _on_toggle_pause(self, *_args) -> None:
        self._on_toggle_pause_callback()

    def _on_check_now(self, *_args) -> None:
        self._on_check_now_callback()

    def _on_open_history(self, *_args) -> None:
        self._on_open_history_callback()

    def _on_quit(self, *_args) -> None:
        self._on_quit_callback()

    def _on_popup_menu(self, icon, button: int, activate_time: int) -> None:
        if self._menu is None:
            return
        self._menu.popup(
            None,
            None,
            Gtk.StatusIcon.position_menu,
            icon,
            button,
            activate_time,
        )

    def set_paused(self, paused: bool) -> None:
        if self._pause_item is not None:
            self._pause_item.set_label(
                "Resume Monitoring" if paused else "Pause Monitoring"
            )

    def update(
        self,
        *,
        kp_text: str | None,
        primary_color: str | None,
        health_text: str,
        paused: bool,
    ) -> None:
        icon = self._icon
        if icon is None:
            return
        visible_text = kp_text if kp_text else "—"
        color = primary_color if primary_color else "#343a46"
        self._set_badge(visible_text, color)
        kp_tooltip = f"Kp {kp_text}" if kp_text else "no operational Kp"
        runtime_text = f"PAUSED · {health_text}" if paused else health_text
        icon.set_tooltip_text(f"Kp Index — {kp_tooltip}\n{runtime_text}")
        self.set_paused(paused)

    def _set_badge(self, text: str, color: str) -> None:
        key = (text, color)
        if self._icon is None or key == self._badge_key:
            return
        pixbuf = self._badge_renderer(text, color)
        self._icon.set_from_pixbuf(pixbuf)
        self._badge_key = key

    @staticmethod
    def _render_badge(text: str, color: str):
        safe_text = escape(text)
        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="44" height="44" viewBox="0 0 44 44">
<rect width="44" height="44" rx="9" fill="{escape(color)}"/>
<text x="22" y="23" text-anchor="middle" dominant-baseline="middle"
      font-family="sans-serif" font-size="17" font-weight="700" fill="#ffffff">{safe_text}</text>
</svg>"""
        loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
        loader.write(svg.encode("utf-8"))
        loader.close()
        pixbuf = loader.get_pixbuf()
        if pixbuf is None:
            raise RuntimeError("numeric panel badge rendering produced no image")
        return pixbuf

    def close(self) -> None:
        icon = self._icon
        self._icon = None
        self._menu = None
        self._pause_item = None
        self._badge_key = None
        if icon is not None:
            try:
                icon.set_visible(False)
            except Exception:
                pass
