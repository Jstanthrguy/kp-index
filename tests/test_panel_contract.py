from __future__ import annotations

import ast
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from space_weather_monitor.panel import PanelAdapter


ROOT = Path(__file__).resolve().parents[1]
PANEL_PATH = ROOT / "space_weather_monitor" / "panel.py"
APP_PATH = ROOT / "space_weather_monitor" / "app.py"


class FakeItem:
    def __init__(self, label: str | None = None) -> None:
        self.label = label
        self.signals: dict[str, object] = {}

    def connect(self, name, callback) -> None:
        self.signals[name] = callback

    def set_label(self, label: str) -> None:
        self.label = label


class FakeMenu:
    def __init__(self) -> None:
        self.items: list[FakeItem] = []
        self.popup_calls: list[tuple[object, ...]] = []

    def append(self, item: FakeItem) -> None:
        self.items.append(item)

    def show_all(self) -> None:
        pass

    def popup(self, *args) -> None:
        self.popup_calls.append(args)


class FakeIcon:
    def __init__(self, *, embedded: bool = True) -> None:
        self.embedded = embedded
        self.visible = False
        self.signals: dict[str, object] = {}
        self.pixbufs: list[object] = []
        self.tooltips: list[str] = []

    def connect(self, name, callback) -> None:
        self.signals[name] = callback

    def set_from_pixbuf(self, pixbuf) -> None:
        self.pixbufs.append(pixbuf)

    def set_tooltip_text(self, tooltip: str) -> None:
        self.tooltips.append(tooltip)

    def set_visible(self, visible: bool) -> None:
        self.visible = visible

    def get_visible(self) -> bool:
        return self.visible

    def is_embedded(self) -> bool:
        return self.embedded


def fake_gtk():
    return SimpleNamespace(
        Menu=FakeMenu,
        MenuItem=FakeItem,
        SeparatorMenuItem=lambda: FakeItem(),
        StatusIcon=SimpleNamespace(position_menu=object()),
    )


class PanelAdapterTests(unittest.TestCase):
    def make_adapter(self):
        icon = FakeIcon()
        renderer = Mock(side_effect=lambda text, color: (text, color))
        callbacks = {
            "on_open": Mock(),
            "on_toggle_pause": Mock(),
            "on_check_now": Mock(),
            "on_open_history": Mock(),
            "on_quit": Mock(),
        }
        factory = Mock(return_value=icon)
        with patch("space_weather_monitor.panel.Gtk", fake_gtk()):
            adapter = PanelAdapter(
                **callbacks,
                status_icon_factory=factory,
                badge_renderer=renderer,
            )
        return adapter, icon, renderer, callbacks, factory

    def test_one_status_icon_and_unchanged_badge_is_not_regenerated(self) -> None:
        adapter, icon, renderer, _callbacks, factory = self.make_adapter()

        adapter.update(
            kp_text="3.33",
            primary_color="#123456",
            health_text="CURRENT · checked 1s ago",
            paused=False,
        )
        adapter.update(
            kp_text="3.33",
            primary_color="#123456",
            health_text="CURRENT · checked 2s ago",
            paused=False,
        )

        factory.assert_called_once_with()
        self.assertEqual(2, renderer.call_count)  # initial no-data plus Kp 3.33
        self.assertEqual(2, len(icon.pixbufs))
        self.assertIn("checked 2s ago", icon.tooltips[-1])

    def test_left_click_and_menu_forward_required_actions(self) -> None:
        adapter, icon, _renderer, callbacks, _factory = self.make_adapter()
        labels = [item.label for item in adapter._menu.items]
        self.assertEqual(
            [
                "Open Kp Index",
                "Pause Monitoring",
                "Check Now",
                None,
                "Kp History Viewer",
                None,
                "Quit Kp Index",
            ],
            labels,
        )

        icon.signals["activate"](icon)
        adapter._menu.items[0].signals["activate"]()
        adapter._menu.items[1].signals["activate"]()
        adapter._menu.items[2].signals["activate"]()
        adapter._menu.items[4].signals["activate"]()
        adapter._menu.items[6].signals["activate"]()

        self.assertEqual(2, callbacks["on_open"].call_count)
        callbacks["on_toggle_pause"].assert_called_once_with()
        callbacks["on_check_now"].assert_called_once_with()
        callbacks["on_open_history"].assert_called_once_with()
        callbacks["on_quit"].assert_called_once_with()

    def test_pause_label_and_transport_usability_are_synchronized(self) -> None:
        adapter, icon, _renderer, _callbacks, _factory = self.make_adapter()
        self.assertTrue(adapter.is_usable())
        adapter.update(
            kp_text="3.33",
            primary_color="#123456",
            health_text="CURRENT · checked 19s ago",
            paused=True,
        )
        self.assertEqual("Resume Monitoring", adapter._pause_item.label)
        self.assertIn("PAUSED · CURRENT · checked 19s ago", icon.tooltips[-1])
        icon.embedded = False
        self.assertFalse(adapter.is_usable())

    def test_failed_status_icon_construction_is_safe_fallback(self) -> None:
        with patch("space_weather_monitor.panel.Gtk", fake_gtk()):
            adapter = PanelAdapter(
                on_open=Mock(),
                on_toggle_pause=Mock(),
                on_check_now=Mock(),
                on_open_history=Mock(),
                on_quit=Mock(),
                status_icon_factory=Mock(side_effect=RuntimeError("no systray")),
            )
        self.assertFalse(adapter.available)
        self.assertFalse(adapter.is_usable())


class PanelOwnershipTests(unittest.TestCase):
    def test_history_launch_authority_stays_in_application(self) -> None:
        panel_source = PANEL_PATH.read_text(encoding="utf-8")
        app_source = APP_PATH.read_text(encoding="utf-8")

        self.assertNotIn("DesktopAppInfo", panel_source)
        self.assertNotIn("kp-history-sidecar.desktop", panel_source)
        self.assertIn(
            "on_open_history=self._open_history_viewer",
            app_source,
        )
        self.assertIn(
            'Gio.DesktopAppInfo.new("kp-history-sidecar.desktop")',
            app_source,
        )

    def test_adapter_owns_no_monitoring_or_output_authority(self) -> None:
        source = PANEL_PATH.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imported_names = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, (ast.Import, ast.ImportFrom))
            for alias in node.names
        }
        for forbidden in (
            "NoaaClient",
            "AlertEngine",
            "Notifier",
            "threading",
            "GLib",
            "SpaceWeatherSnapshot",
        ):
            self.assertNotIn(forbidden, imported_names)
            self.assertNotIn(forbidden, source)
        for forbidden_call in (
            "timeout_add",
            "idle_add",
            "fetch_snapshot",
            "save_state",
            "save_config",
        ):
            self.assertNotIn(forbidden_call, source)


if __name__ == "__main__":
    unittest.main()
