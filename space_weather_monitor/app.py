from __future__ import annotations

import signal
import threading
from datetime import timedelta
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gio, GLib, Gtk, Pango  # noqa: E402

from .alert_engine import AlertEngine
from .config import load_config, load_state, save_config, save_state
from .models import GeomagneticOutlookDay, SpaceWeatherSnapshot
from .noaa_client import NoaaClient, active_warning_max, forecast_max, observed_max
from .notifiers import Notifier
from .presentation import classify_data_health, observation_is_stale
from .util import human_age, kp_class, kp_color_hex, kp_to_g_level, parse_noaa_datetime, utc_now


CSS = b"""
window { background: #20242b; color: #f2f2f2; }
label { color: #f2f2f2; }
.dim { color: #b7bdc8; }
.value { font-size: 34px; font-weight: bold; }
.status-calm { color: #8fd19e; font-weight: bold; }
.status-active { color: #ffd166; font-weight: bold; }
.status-storm { color: #ff8c69; font-weight: bold; }
.status-error { color: #ff6b6b; font-weight: bold; }
.status-fallback { color: #f0b86e; font-weight: bold; }
.section-title { font-weight: bold; }
"""


class SettingsDialog(Gtk.Dialog):
    """Editable operator settings with explicit Apply and Save behavior."""

    def __init__(self, parent: "MonitorWindow", config: dict[str, Any]) -> None:
        super().__init__(title="Space Weather Monitor Settings", transient_for=parent, modal=True)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.apply_button = self.add_button("Apply", Gtk.ResponseType.APPLY)
        self.save_button = self.add_button("Save", Gtk.ResponseType.OK)
        self.set_default_response(Gtk.ResponseType.OK)
        self.set_destroy_with_parent(True)
        self.set_default_size(600, 560)
        self.set_resizable(True)
        self.set_keep_above(bool(parent.config.get("always_on_top", True)))
        self._config = dict(config)
        self.controls: dict[str, Gtk.Widget] = {}
        self._dirty = False

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_border_width(10)
        self.get_content_area().add(outer)

        notebook = Gtk.Notebook()
        notebook.set_hexpand(True)
        notebook.set_vexpand(True)
        outer.pack_start(notebook, True, True, 0)

        alerts_grid = self._new_tab(notebook, "Alerts")
        row = 0
        row = self._section(alerts_grid, row, "Display")
        row = self._threshold_combo(alerts_grid, row, "Visual activity threshold", "visual_threshold")
        row = self._section(alerts_grid, row, "Desktop notifications")
        row = self._check(alerts_grid, row, "Enable desktop notifications", "notifications_enabled")
        row = self._threshold_combo(alerts_grid, row, "Notification threshold", "notification_threshold")
        row = self._section(alerts_grid, row, "Speech and sound")
        row = self._check(alerts_grid, row, "Enable spoken alerts", "speech_enabled")
        row = self._threshold_combo(alerts_grid, row, "Speech threshold", "speech_threshold")
        row = self._spin(alerts_grid, row, "Speech rate (-100 to 100)", "speech_rate", -100, 100, 10)
        row = self._check(alerts_grid, row, "Play a warning sound with critical alerts", "sound_enabled")
        row = self._section(alerts_grid, row, "Threshold behavior")
        row = self._check(
            alerts_grid,
            row,
            "Alert immediately when starting above a threshold",
            "alert_on_start_if_above_threshold",
        )
        row = self._spin(alerts_grid, row, "Repeat active alert every (minutes; 0 = off)", "repeat_minutes", 0, 1440, 5)
        row = self._spin(alerts_grid, row, "Re-arm after remaining below threshold (minutes)", "rearm_below_minutes", 0, 1440, 5)
        self._note(
            alerts_grid,
            row,
            "All values remain editable even while their output channel is disabled. Saved values become active when the channel is enabled.",
        )

        messages_grid = self._new_tab(notebook, "NOAA Messages")
        row = 0
        row = self._section(messages_grid, row, "Official product notifications")
        row = self._check(messages_grid, row, "NOAA threshold alerts", "official_alert_notifications")
        row = self._check(messages_grid, row, "NOAA warnings and extended warnings", "official_warning_notifications")
        row = self._check(messages_grid, row, "NOAA storm watches", "official_watch_notifications")
        row = self._check(messages_grid, row, "Geomagnetic sudden impulses", "sudden_impulse_notifications")
        row = self._section(messages_grid, row, "Official product speech")
        row = self._check(messages_grid, row, "Speak enabled official NOAA messages", "official_message_speech")
        self._note(
            messages_grid,
            row,
            "These choices are independently configurable. Desktop or speech delivery occurs only when the corresponding output is enabled on the Alerts tab.",
        )

        behavior_grid = self._new_tab(notebook, "Behavior")
        row = 0
        row = self._section(behavior_grid, row, "Window")
        row = self._check(behavior_grid, row, "Keep window above other windows", "always_on_top")
        row = self._check(behavior_grid, row, "Launch minimized", "launch_minimized")
        row = self._section(behavior_grid, row, "Quiet hours")
        row = self._check(behavior_grid, row, "Enable quiet hours", "quiet_hours_enabled")
        row = self._text(behavior_grid, row, "Start (HH:MM)", "quiet_hours_start")
        row = self._text(behavior_grid, row, "End (HH:MM)", "quiet_hours_end")
        row = self._check(behavior_grid, row, "Suppress desktop notifications", "quiet_suppresses_notifications")
        row = self._check(behavior_grid, row, "Suppress speech", "quiet_suppresses_speech")
        self._note(
            behavior_grid,
            row,
            "Quiet-hour times and suppression choices remain editable before quiet hours are enabled.",
        )
        row += 1

        advanced = Gtk.Expander(label="Advanced source timing")
        advanced.set_margin_top(12)
        advanced.set_hexpand(True)
        advanced_grid = Gtk.Grid(column_spacing=12, row_spacing=10, margin=12)
        advanced.add(advanced_grid)
        advanced_row = 0
        advanced_row = self._spin(advanced_grid, advanced_row, "Polling interval (seconds)", "poll_interval_seconds", 30, 3600, 30)
        advanced_row = self._spin(advanced_grid, advanced_row, "Network timeout (seconds)", "network_timeout_seconds", 3, 60, 1)
        advanced_row = self._spin(advanced_grid, advanced_row, "Minute estimate stale after (minutes)", "stale_after_minutes", 1, 180, 1)
        self._spin(
            advanced_grid,
            advanced_row,
            "Completed 3-hour observation stale after (minutes)",
            "fallback_stale_after_minutes",
            180,
            720,
            30,
        )
        behavior_grid.attach(advanced, 0, row, 2, 1)
        row += 1

        test_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        test_box.set_margin_top(12)
        notification_test = Gtk.Button(label="Test notification")
        notification_test.connect("clicked", parent._test_notification)
        speech_test = Gtk.Button(label="Test speech")
        speech_test.connect("clicked", parent._test_speech)
        test_box.pack_start(notification_test, False, False, 0)
        test_box.pack_start(speech_test, False, False, 0)
        behavior_grid.attach(test_box, 0, row, 2, 1)

        self.feedback = Gtk.Label(label="Change any value, then choose Apply or Save.", xalign=0)
        self.feedback.set_line_wrap(True)
        self.feedback.get_style_context().add_class("dim")
        outer.pack_end(self.feedback, False, False, 0)

        self._wire_change_tracking()
        self.show_all()
        self._set_dirty(False)

    def _new_tab(self, notebook: Gtk.Notebook, name: str) -> Gtk.Grid:
        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        viewport = Gtk.Viewport.new(None, None)
        viewport.set_shadow_type(Gtk.ShadowType.NONE)
        grid = Gtk.Grid(column_spacing=14, row_spacing=10, margin=16)
        grid.set_column_homogeneous(False)
        grid.set_hexpand(True)
        viewport.add(grid)
        scroller.add(viewport)
        notebook.append_page(scroller, Gtk.Label(label=name))
        return grid

    def _section(self, grid: Gtk.Grid, row: int, text: str) -> int:
        if row:
            separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            separator.set_margin_top(6)
            grid.attach(separator, 0, row, 2, 1)
            row += 1
        label = Gtk.Label(label=text, xalign=0)
        label.get_style_context().add_class("section-title")
        grid.attach(label, 0, row, 2, 1)
        return row + 1

    @staticmethod
    def _label(grid: Gtk.Grid, row: int, text: str) -> None:
        label = Gtk.Label(label=text, xalign=0)
        grid.attach(label, 0, row, 1, 1)

    @staticmethod
    def _note(grid: Gtk.Grid, row: int, text: str) -> int:
        label = Gtk.Label(label=text, xalign=0)
        label.set_line_wrap(True)
        label.set_max_width_chars(62)
        label.get_style_context().add_class("dim")
        grid.attach(label, 0, row, 2, 1)
        return row + 1

    @staticmethod
    def _make_editable(control: Gtk.Widget) -> None:
        control.set_sensitive(True)
        control.set_can_focus(True)
        if hasattr(control, "set_editable"):
            control.set_editable(True)

    def _threshold_combo(self, grid: Gtk.Grid, row: int, label: str, key: str) -> int:
        self._label(grid, row, label)
        control = Gtk.ComboBoxText()
        for value in range(10):
            _level, scale = kp_to_g_level(float(value))
            suffix = "Active" if value == 4 else scale if value >= 5 else "Quiet"
            control.append(str(value), f"Kp {value} · {suffix}")
        control.set_active_id(str(int(round(float(self._config[key])))))
        control.set_hexpand(True)
        self._make_editable(control)
        self.controls[key] = control
        grid.attach(control, 1, row, 1, 1)
        return row + 1

    def _spin(self, grid, row, label, key, minimum, maximum, step):
        self._label(grid, row, label)
        control = Gtk.SpinButton.new_with_range(minimum, maximum, step)
        control.set_value(float(self._config[key]))
        control.set_numeric(True)
        control.set_hexpand(True)
        self._make_editable(control)
        self.controls[key] = control
        grid.attach(control, 1, row, 1, 1)
        return row + 1

    def _check(self, grid, row, label, key):
        control = Gtk.CheckButton(label=label)
        control.set_active(bool(self._config[key]))
        self._make_editable(control)
        self.controls[key] = control
        grid.attach(control, 0, row, 2, 1)
        return row + 1

    def _text(self, grid, row, label, key):
        self._label(grid, row, label)
        control = Gtk.Entry()
        control.set_text(str(self._config[key]))
        control.set_hexpand(True)
        self._make_editable(control)
        self.controls[key] = control
        grid.attach(control, 1, row, 1, 1)
        return row + 1

    def _wire_change_tracking(self) -> None:
        for control in self.controls.values():
            if isinstance(control, Gtk.SpinButton):
                control.connect("value-changed", self._mark_dirty)
            elif isinstance(control, Gtk.ComboBoxText):
                control.connect("changed", self._mark_dirty)
            elif isinstance(control, Gtk.CheckButton):
                control.connect("toggled", self._mark_dirty)
            elif isinstance(control, Gtk.Entry):
                control.connect("changed", self._mark_dirty)

    def _mark_dirty(self, *_args) -> None:
        self._set_dirty(True)

    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = dirty
        self.apply_button.set_sensitive(dirty)
        self.feedback.get_style_context().remove_class("status-error")
        if dirty:
            self.feedback.set_text("Unsaved settings changes.")
        else:
            self.feedback.set_text("Settings are saved. All displayed values remain editable.")

    def mark_applied(self, config: dict[str, Any]) -> None:
        self._config = dict(config)
        self._set_dirty(False)
        self.feedback.set_text("Settings applied and saved.")

    def show_validation_error(self, detail: str) -> None:
        self.feedback.set_text(f"Not saved: {detail}")
        self.feedback.get_style_context().add_class("status-error")

    def result(self) -> dict[str, Any]:
        result = dict(self._config)
        for key, control in self.controls.items():
            if isinstance(control, Gtk.SpinButton):
                result[key] = int(control.get_value())
            elif isinstance(control, Gtk.ComboBoxText):
                active = control.get_active_id()
                if active is None:
                    raise ValueError(f"{key} has no selected threshold")
                result[key] = float(active)
            elif isinstance(control, Gtk.CheckButton):
                result[key] = control.get_active()
            elif isinstance(control, Gtk.Entry):
                result[key] = control.get_text().strip()
        return result


class DetailsDialog(Gtk.Dialog):
    def __init__(self, parent: Gtk.Window, snapshot: SpaceWeatherSnapshot, config: dict[str, Any]) -> None:
        super().__init__(title="Space Weather Details", transient_for=parent, modal=True)
        self.add_button(Gtk.STOCK_CLOSE, Gtk.ResponseType.CLOSE)
        self.set_destroy_with_parent(True)
        self.set_default_size(640, 620)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=16)
        scroller.add(outer)
        self.get_content_area().add(scroller)

        now = utc_now()
        summary = Gtk.Grid(column_spacing=14, row_spacing=7)
        outer.pack_start(summary, False, False, 0)
        row = 0
        if snapshot.kp is not None:
            _level, scale = kp_to_g_level(snapshot.kp.estimated_kp)
            row = self._detail_row(summary, row, "Current operational Kp", f"{snapshot.kp.estimated_kp:.2f} · {scale}")
        peak = observed_max(snapshot.forecast, now=now)
        if peak is not None:
            _level, scale = kp_to_g_level(peak.kp)
            interval = parent._format_interval(peak.time_utc, peak.period_end_utc)
            row = self._detail_row(summary, row, "Highest observed in 24h", f"Kp {peak.kp:.2f} · {scale} · {interval}")
        warning = active_warning_max(snapshot.alerts, now=now)
        if warning is not None:
            end = warning.valid_to_utc.astimezone().strftime("%a %H:%M %Z") if warning.valid_to_utc else "unknown"
            row = self._detail_row(summary, row, "Active NOAA warning", f"Kp {warning.threshold_kp} · until {end}")
        maximum = forecast_max(snapshot.forecast, now=now)
        if maximum is not None:
            _level, scale = kp_to_g_level(maximum.kp)
            row = self._detail_row(
                summary,
                row,
                "24h forecast maximum",
                f"Kp {maximum.kp:.2f} · {scale} · {maximum.time_utc.astimezone():%a %H:%M %Z}",
            )
        if snapshot.hold_kp_class is not None:
            hold_level = min(5, max(1, snapshot.hold_kp_class - 4))
            row = self._detail_row(summary, row, "Held alert state", f"G{hold_level} · {snapshot.hold_reason}")

        watch = next((alert for alert in snapshot.alerts if self._watch_is_current(alert, now)), None)
        if watch is not None:
            watch_frame = Gtk.Frame(label="Current NOAA watch")
            watch_label = Gtk.Label(xalign=0, yalign=0)
            window = self._validity_window(watch)
            watch_label.set_text(f"{watch.headline}\n{window}\nIssued {watch.issue_time_utc.astimezone():%Y-%m-%d %H:%M %Z}")
            watch_label.set_line_wrap(True)
            watch_label.set_margin_start(10)
            watch_label.set_margin_end(10)
            watch_label.set_margin_top(8)
            watch_label.set_margin_bottom(8)
            watch_frame.add(watch_label)
            outer.pack_start(watch_frame, False, False, 0)

        outlook_frame = Gtk.Frame(label="NOAA three-day geomagnetic probabilities")
        outlook_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin=10)
        outlook_frame.add(outlook_box)
        if snapshot.outlook is None:
            text = "Unavailable"
            if "outlook" in snapshot.errors:
                text += " · " + parent._short_error(snapshot.errors["outlook"])
            outlook_box.pack_start(Gtk.Label(label=text, xalign=0), False, False, 0)
        else:
            table = Gtk.Grid(column_spacing=18, row_spacing=7)
            outlook_box.pack_start(table, False, False, 0)
            headers = ("Date (UTC)", "Kp ≥4", "Kp ≥5 · G1", "Kp ≥6 · G2", "Kp ≥7 · G3+")
            for column, text in enumerate(headers):
                label = Gtk.Label(label=text)
                label.get_style_context().add_class("section-title")
                table.attach(label, column, 0, 1, 1)
            for index, day in enumerate(snapshot.outlook.days, start=1):
                self._outlook_row(table, index, day)
            issued = snapshot.outlook.issued_at_utc.astimezone().strftime("%Y-%m-%d %H:%M %Z")
            note = Gtk.Label(
                label=(
                    f"Issued {issued}. Values are cumulative thresholds calculated from NOAA's mutually exclusive "
                    "Active, Minor, Moderate, and Strong–Extreme daily probability categories."
                ),
                xalign=0,
            )
            note.set_line_wrap(True)
            note.get_style_context().add_class("dim")
            outlook_box.pack_start(note, False, False, 0)
        outer.pack_start(outlook_frame, False, False, 0)

        message_frame = Gtk.Frame(label="Latest official geomagnetic message")
        message_scroller = Gtk.ScrolledWindow()
        message_scroller.set_min_content_height(180)
        message = Gtk.TextView()
        message.set_editable(False)
        message.set_cursor_visible(False)
        message.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
        if snapshot.alerts:
            message.get_buffer().set_text(snapshot.alerts[0].message)
        else:
            message.get_buffer().set_text("No current geomagnetic message was available.")
        message_scroller.add(message)
        message_frame.add(message_scroller)
        outer.pack_start(message_frame, True, True, 0)

        self.show_all()

    @staticmethod
    def _detail_row(grid: Gtk.Grid, row: int, heading: str, value: str) -> int:
        heading_label = Gtk.Label(label=heading, xalign=0)
        heading_label.get_style_context().add_class("dim")
        value_label = Gtk.Label(label=value, xalign=0)
        value_label.set_line_wrap(True)
        grid.attach(heading_label, 0, row, 1, 1)
        grid.attach(value_label, 1, row, 1, 1)
        return row + 1

    @staticmethod
    def _outlook_row(grid: Gtk.Grid, row: int, day: GeomagneticOutlookDay) -> None:
        cumulative = day.cumulative_threshold_probabilities
        values = (
            day.date_utc.strftime("%a %b %d"),
            f"{cumulative[4]}%",
            f"{cumulative[5]}%",
            f"{cumulative[6]}%",
            f"{cumulative[7]}%",
        )
        for column, value in enumerate(values):
            grid.attach(Gtk.Label(label=value), column, row, 1, 1)

    @staticmethod
    def _watch_is_current(alert, now) -> bool:
        if not alert.is_watch:
            return False
        if alert.valid_from_utc is not None and now < alert.valid_from_utc:
            return True
        if alert.valid_to_utc is not None:
            return now <= alert.valid_to_utc
        return (now - alert.issue_time_utc) <= timedelta(days=3)

    @staticmethod
    def _validity_window(alert) -> str:
        if alert.valid_from_utc and alert.valid_to_utc:
            return (
                f"Valid {alert.valid_from_utc.astimezone():%a %b %d %H:%M %Z} – "
                f"{alert.valid_to_utc.astimezone():%a %b %d %H:%M %Z}"
            )
        if alert.valid_to_utc:
            return f"Valid until {alert.valid_to_utc.astimezone():%a %b %d %H:%M %Z}"
        return "Validity window not published in the parsed message"


class MonitorWindow(Gtk.ApplicationWindow):
    def __init__(self, application: Gtk.Application, start_monitoring: bool = True) -> None:
        super().__init__(application=application, title="Space Weather Monitor")
        self.set_default_size(520, 400)
        self.set_resizable(False)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            self.get_screen(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        self.config = load_config()
        self.state = load_state()
        self.client = NoaaClient(int(self.config["network_timeout_seconds"]))
        self.engine = AlertEngine(self.config, self.state)
        self.notifier = Notifier(self.config, self.state)
        self.snapshot: SpaceWeatherSnapshot | None = None
        self._poll_in_progress = False
        self._manual_refresh_in_progress = False
        self._closing = False
        self._timer_id: int | None = None
        self._initial_refresh_id: int | None = None
        self._poll_thread: threading.Thread | None = None
        self._start_monitoring = bool(start_monitoring)

        self.connect("delete-event", self._on_delete_event)
        self.connect("destroy", self._on_destroy)
        self.set_keep_above(bool(self.config.get("always_on_top", True)))
        self._build_ui()
        if self._start_monitoring:
            self._schedule_timer()
            self._initial_refresh_id = GLib.idle_add(self._initial_refresh)

    def _build_ui(self) -> None:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=14)
        self.add(outer)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        outer.pack_start(top, False, False, 0)

        kp_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        top.pack_start(kp_box, True, True, 0)
        self.kp_title = Gtk.Label(label="OPERATIONAL PLANETARY Kp", xalign=0)
        self.kp_title.get_style_context().add_class("dim")
        kp_box.pack_start(self.kp_title, False, False, 0)
        self.kp_label = Gtk.Label(label="—", xalign=0)
        self.kp_label.get_style_context().add_class("value")
        kp_box.pack_start(self.kp_label, False, False, 0)

        status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        top.pack_end(status_box, False, False, 0)
        self.status_label = Gtk.Label(label="STARTING")
        self.status_label.get_style_context().add_class("status-active")
        status_box.pack_start(self.status_label, False, False, 0)
        self.g_label = Gtk.Label(label="Waiting for NOAA")
        status_box.pack_start(self.g_label, False, False, 0)

        info_grid = Gtk.Grid(column_spacing=12, row_spacing=5)
        outer.pack_start(info_grid, False, False, 0)
        self.updated_label = self._info_row(info_grid, 0, "Primary interval", "Waiting")
        self.minute_label = self._info_row(info_grid, 1, "Developing 1m estimate", "Waiting")
        self.observed_label = self._info_row(info_grid, 2, "Latest 3h observed", "Waiting")
        self.warning_label = self._info_row(info_grid, 3, "Active warning", "Waiting")
        self.forecast_label = self._info_row(info_grid, 4, "24h forecast max", "Waiting")
        self.source_label = self._info_row(info_grid, 5, "Data status", "Connecting")
        self.source_label.set_max_width_chars(56)
        self.source_label.set_ellipsize(Pango.EllipsizeMode.END)

        alert_frame = Gtk.Frame(label="Latest official geomagnetic message")
        outer.pack_start(alert_frame, True, True, 0)
        self.alert_label = Gtk.Label(label="None loaded", xalign=0, yalign=0)
        self.alert_label.set_line_wrap(True)
        self.alert_label.set_max_width_chars(58)
        self.alert_label.set_margin_start(8)
        self.alert_label.set_margin_end(8)
        self.alert_label.set_margin_top(8)
        self.alert_label.set_margin_bottom(8)
        alert_frame.add(self.alert_label)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.pack_end(buttons, False, False, 0)
        self.refresh_button = Gtk.Button(label="Refresh")
        self.refresh_button.connect("clicked", self._manual_refresh)
        buttons.pack_start(self.refresh_button, False, False, 0)
        details = Gtk.Button(label="Details")
        details.connect("clicked", self._open_details)
        buttons.pack_start(details, False, False, 0)
        settings = Gtk.Button(label="Settings")
        settings.connect("clicked", self._open_settings)
        buttons.pack_start(settings, False, False, 0)
        self.mute_button = Gtk.Button(label="Mute 1 hour")
        self.mute_button.connect("clicked", self._toggle_mute)
        buttons.pack_start(self.mute_button, False, False, 0)
        test = Gtk.MenuButton(label="Test")
        menu = Gtk.Menu()
        for label, callback in (
            ("Desktop notification", self._test_notification),
            ("Speech", self._test_speech),
        ):
            item = Gtk.MenuItem(label=label)
            item.connect("activate", callback)
            menu.append(item)
        menu.show_all()
        test.set_popup(menu)
        buttons.pack_end(test, False, False, 0)

        self.show_all()
        if self.config.get("launch_minimized", False):
            self.iconify()

    @staticmethod
    def _info_row(grid: Gtk.Grid, row: int, heading: str, value: str) -> Gtk.Label:
        heading_label = Gtk.Label(label=heading, xalign=0)
        heading_label.get_style_context().add_class("dim")
        value_label = Gtk.Label(label=value, xalign=0)
        grid.attach(heading_label, 0, row, 1, 1)
        grid.attach(value_label, 1, row, 1, 1)
        return value_label

    def _schedule_timer(self) -> None:
        self._remove_source("_timer_id")
        if not self._closing:
            self._timer_id = GLib.timeout_add_seconds(
                int(self.config["poll_interval_seconds"]),
                self._poll_timer_tick,
            )

    def _remove_source(self, attribute: str) -> None:
        source_id = getattr(self, attribute)
        if source_id is not None:
            try:
                GLib.source_remove(source_id)
            except (TypeError, ValueError):
                pass
            setattr(self, attribute, None)

    def _initial_refresh(self) -> bool:
        # GLib idle callbacks repeat while they return True. The initial fetch must
        # be one-shot; using refresh() directly here caused an unbounded idle loop.
        self._initial_refresh_id = None
        if not self._closing:
            self.refresh()
        return False

    def _poll_timer_tick(self) -> bool:
        if self._closing:
            self._timer_id = None
            return False
        self.refresh()
        return True

    def _manual_refresh(self, *_args) -> None:
        self.refresh(manual=True)

    def refresh(self, manual: bool = False) -> None:
        if self._closing or self._poll_in_progress:
            return
        self._poll_in_progress = True
        self._manual_refresh_in_progress = bool(manual)
        if manual:
            self.refresh_button.set_label("Refreshing…")
            self.refresh_button.set_sensitive(False)
        self._poll_thread = threading.Thread(
            target=self._poll_worker,
            name="space-weather-noaa-refresh",
            daemon=True,
        )
        self._poll_thread.start()

    def _poll_worker(self) -> None:
        try:
            snapshot = self.client.fetch_snapshot()
        except Exception as exc:  # defensive process boundary
            snapshot = SpaceWeatherSnapshot(fetched_at_utc=utc_now())
            snapshot.errors["client"] = f"Unexpected {type(exc).__name__}: {exc}"
        if not self._closing:
            GLib.idle_add(self._apply_snapshot, snapshot)

    def _apply_snapshot(self, snapshot: SpaceWeatherSnapshot) -> bool:
        if self._closing:
            return False
        self._poll_in_progress = False
        if self._manual_refresh_in_progress:
            self.refresh_button.set_label("Refresh")
            self.refresh_button.set_sensitive(True)
        self._manual_refresh_in_progress = False
        self.snapshot = snapshot
        events = self.engine.update(snapshot)
        failures: list[str] = []
        for event in events:
            failures.extend(self.notifier.deliver(event))
        save_state(self.state)
        self._render(snapshot, failures)
        return False

    def _render(self, snapshot: SpaceWeatherSnapshot, failures: list[str]) -> None:
        now = utc_now()
        self._set_status_class("status-calm")
        if snapshot.kp is None:
            self.kp_title.set_text("OPERATIONAL PLANETARY Kp")
            self.kp_label.set_text("—")
            self.g_label.set_text("No authoritative value")
            self.status_label.set_text("OFFLINE")
            self._set_status_class("status-error")
            self.updated_label.set_text("No current three-hour or provisional observation")
        else:
            observation = snapshot.kp
            kp = observation.estimated_kp
            stale = observation_is_stale(observation, self.config, now)
            _level, label = kp_to_g_level(kp)
            title_by_kind = {
                "three_hour_current_estimated": "CURRENT 3-HOUR Kp ESTIMATE",
                "three_hour_current_observed": "CURRENT 3-HOUR OBSERVED Kp",
                "three_hour_observed": "LATEST OBSERVED PLANETARY Kp",
                "minute_only": "DEVELOPING 1-MINUTE Kp",
            }
            self.kp_title.set_text(title_by_kind.get(observation.source_kind, "OPERATIONAL PLANETARY Kp"))
            self.kp_label.set_markup(f'<span foreground="{kp_color_hex(kp)}">{kp:.2f}</span>')
            primary_class = kp_class(kp)
            hold_class = snapshot.hold_kp_class or 0
            state_class = max(primary_class, hold_class)
            if hold_class > primary_class:
                hold_level = min(5, max(1, hold_class - 4))
                self.status_label.set_text(f"G{hold_level} ALERT HELD")
                self.g_label.set_text(f"Current: {label} · Kp {kp:.2f}")
                self.g_label.set_tooltip_text(snapshot.hold_reason)
            elif observation.drives_threshold_alerts:
                self.g_label.set_text(f"{label} · Kp class {primary_class}")
                self.g_label.set_tooltip_text(None)
            else:
                self.g_label.set_text(f"Provisional only · {label}")
                self.g_label.set_tooltip_text(None)
            self.updated_label.set_text(self._format_primary_observation(observation, now))

            if stale:
                self.status_label.set_text("STALE")
                self._set_status_class("status-error")
            elif not observation.drives_threshold_alerts and hold_class >= 5:
                self._set_status_class("status-storm")
            elif not observation.drives_threshold_alerts:
                self.status_label.set_text("PROVISIONAL")
                self._set_status_class("status-fallback")
            elif state_class >= 5:
                if hold_class <= primary_class:
                    level = min(5, max(1, state_class - 4))
                    self.status_label.set_text(f"G{level} STORM")
                self._set_status_class("status-storm")
            elif state_class >= float(self.config["visual_threshold"]):
                self.status_label.set_text("ACTIVE")
                self._set_status_class("status-active")
            elif observation.source_kind == "three_hour_observed":
                self.status_label.set_text("OBSERVED")
                self._set_status_class("status-fallback")
            else:
                self.status_label.set_text("CURRENT")

        if snapshot.minute_kp is not None:
            minute = snapshot.minute_kp
            age = (now - minute.time_utc).total_seconds()
            local = minute.time_utc.astimezone().strftime("%H:%M %Z")
            self.minute_label.set_text(f"Kp {minute.estimated_kp:.2f} · {local} · {human_age(age)} old")
        elif "minute_kp" in snapshot.errors:
            self.minute_label.set_text("Unavailable · " + self._short_error(snapshot.errors["minute_kp"]))
        else:
            self.minute_label.set_text("Unavailable")

        if snapshot.observed_kp is not None:
            observed = snapshot.observed_kp
            interval = self._format_interval(observed.time_utc, observed.period_end_utc)
            _level, observed_label = kp_to_g_level(observed.estimated_kp)
            self.observed_label.set_text(f"Kp {observed.estimated_kp:.2f} · {observed_label} · {interval}")
        elif "observed_kp" in snapshot.errors:
            self.observed_label.set_text("Unavailable · " + self._short_error(snapshot.errors["observed_kp"]))
        else:
            self.observed_label.set_text("Unavailable")

        warning = active_warning_max(snapshot.alerts, now=now)
        if warning is not None:
            valid_to = warning.valid_to_utc.astimezone().strftime("%a %H:%M %Z") if warning.valid_to_utc else "unknown"
            scale = warning.noaa_scale or kp_to_g_level(float(warning.threshold_kp or 0))[1]
            self.warning_label.set_text(f"Kp {warning.threshold_kp} · {scale} · until {valid_to}")
        elif "alerts" in snapshot.errors:
            self.warning_label.set_text("Unknown · official messages unavailable")
        else:
            self.warning_label.set_text("None active")

        maximum = forecast_max(snapshot.forecast, now=now)
        if maximum:
            local = maximum.time_utc.astimezone().strftime("%a %H:%M")
            _level, label = kp_to_g_level(maximum.kp)
            self.forecast_label.set_text(f"Kp {maximum.kp:.2f} · {label} · {local}")
        elif "forecast" in snapshot.errors:
            self.forecast_label.set_text("Unavailable · " + self._short_error(snapshot.errors["forecast"]))
        else:
            self.forecast_label.set_text("No future forecast points")

        if snapshot.alerts:
            latest = snapshot.alerts[0]
            local = latest.issue_time_utc.astimezone().strftime("%Y-%m-%d %H:%M %Z")
            scale = f" · {latest.noaa_scale}" if latest.noaa_scale else ""
            self.alert_label.set_text(f"{latest.headline}{scale}\nIssued {local} · {latest.product_id}")
        elif "alerts" in snapshot.errors:
            self.alert_label.set_text("Official messages unavailable\n" + self._short_error(snapshot.errors["alerts"]))
        else:
            self.alert_label.set_text("No current geomagnetic message")

        health = classify_data_health(snapshot, self.config, now=now, output_failures=failures)
        self.source_label.set_text(health.text)
        details = []
        if health.tooltip:
            details.append(health.tooltip)
        if snapshot.hold_reason:
            details.append(f"alert hold: {snapshot.hold_reason}")
        self.source_label.set_tooltip_text("\n".join(details) if details else None)
        self._update_mute_button()

    def _on_delete_event(self, *_args) -> bool:
        self.request_shutdown()
        return True

    def _on_destroy(self, *_args) -> None:
        application = self.get_application()
        self._prepare_shutdown()
        if application is not None:
            application.quit()

    def _prepare_shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._remove_source("_initial_refresh_id")
        self._remove_source("_timer_id")
        self._manual_refresh_in_progress = False
        try:
            save_state(self.state)
        except OSError:
            # Shutdown must not be blocked by a state-file failure.
            pass

    def request_shutdown(self) -> None:
        application = self.get_application()
        if not self._closing:
            self._prepare_shutdown()
            self.destroy()
        if application is not None:
            application.quit()

    def _format_primary_observation(self, observation, now) -> str:
        if observation.period_end_utc is not None:
            interval = self._format_interval(observation.time_utc, observation.period_end_utc)
            if observation.source_kind == "three_hour_current_estimated":
                return f"{interval} · current NOAA estimate"
            if observation.source_kind == "three_hour_current_observed":
                return f"{interval} · current observed interval"
            return f"{interval} · latest completed observation"
        local = observation.time_utc.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        age = (now - observation.time_utc).total_seconds()
        return f"{local} · {human_age(age)} old · provisional only"

    @staticmethod
    def _format_interval(start_utc, end_utc) -> str:
        if end_utc is None:
            return start_utc.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        start_local = start_utc.astimezone()
        end_local = end_utc.astimezone()
        if start_local.date() == end_local.date():
            return f"{start_local:%H:%M}–{end_local:%H:%M %Z}"
        return f"{start_local:%Y-%m-%d %H:%M}–{end_local:%Y-%m-%d %H:%M %Z}"

    @staticmethod
    def _short_error(error: str, limit: int = 72) -> str:
        compact = " ".join(str(error).split())
        return compact if len(compact) <= limit else compact[: limit - 1] + "…"

    def _set_status_class(self, class_name: str) -> None:
        context = self.status_label.get_style_context()
        for name in ("status-calm", "status-active", "status-storm", "status-error", "status-fallback"):
            context.remove_class(name)
        context.add_class(class_name)

    def _open_details(self, *_args) -> None:
        if self.snapshot is None:
            self._show_error("Details are not available yet", "The first NOAA refresh has not completed.")
            return
        dialog = DetailsDialog(self, self.snapshot, self.config)
        dialog.run()
        dialog.destroy()

    def _open_settings(self, *_args) -> None:
        dialog = SettingsDialog(self, self.config)
        while True:
            response = dialog.run()
            if response not in (Gtk.ResponseType.APPLY, Gtk.ResponseType.OK):
                break
            try:
                updated = dialog.result()
                self._apply_settings(updated)
                dialog.mark_applied(self.config)
            except (ValueError, OSError) as exc:
                dialog.show_validation_error(str(exc))
                continue
            if response == Gtk.ResponseType.OK:
                break
        dialog.destroy()

    def _apply_settings(self, updated: dict[str, Any]) -> None:
        save_config(updated)
        self.config = load_config()
        self.client = NoaaClient(int(self.config["network_timeout_seconds"]))
        self.engine.config = self.config
        self.notifier.config = self.config
        self.set_keep_above(bool(self.config.get("always_on_top", True)))
        if self._start_monitoring:
            self._schedule_timer()
        if self.snapshot is not None:
            self._render(self.snapshot, [])

    def _toggle_mute(self, *_args) -> None:
        now = utc_now()
        muted_until = self.state.get("muted_until")
        if muted_until:
            try:
                if now < parse_noaa_datetime(str(muted_until)):
                    self.state["muted_until"] = None
                else:
                    self.state["muted_until"] = (now + timedelta(hours=1)).isoformat()
            except ValueError:
                self.state["muted_until"] = (now + timedelta(hours=1)).isoformat()
        else:
            self.state["muted_until"] = (now + timedelta(hours=1)).isoformat()
        save_state(self.state)
        self._update_mute_button()

    def _update_mute_button(self) -> None:
        muted_until = self.state.get("muted_until")
        if muted_until:
            try:
                until = parse_noaa_datetime(str(muted_until))
                if utc_now() < until:
                    self.mute_button.set_label(f"Muted until {until.astimezone().strftime('%H:%M')}")
                    return
            except ValueError:
                pass
        self.state["muted_until"] = None
        self.mute_button.set_label("Mute 1 hour")

    def _test_notification(self, *_args) -> None:
        from .models import AlertEvent

        event = AlertEvent(
            kind="test",
            title="Space Weather Monitor test",
            body="Desktop notifications are working.",
            allow_notification=True,
        )
        original = self.config["notifications_enabled"]
        self.config["notifications_enabled"] = True
        failures = self.notifier.deliver(event, bypass_suppression=True)
        self.config["notifications_enabled"] = original
        if failures:
            self._show_error("Notification test failed", "; ".join(failures))

    def _test_speech(self, *_args) -> None:
        from .models import AlertEvent

        event = AlertEvent(
            kind="test",
            title="Space weather monitor test",
            body="Spoken alerts are working.",
            allow_speech=True,
        )
        original = self.config["speech_enabled"]
        self.config["speech_enabled"] = True
        failures = self.notifier.deliver(event, bypass_suppression=True)
        self.config["speech_enabled"] = original
        if failures:
            self._show_error("Speech test failed", "; ".join(failures))

    def _show_error(self, title: str, detail: str) -> None:
        message = Gtk.MessageDialog(
            transient_for=self,
            modal=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.CLOSE,
            text=title,
        )
        message.format_secondary_text(detail)
        message.run()
        message.destroy()


class SpaceWeatherApplication(Gtk.Application):
    def __init__(self, shutdown_smoke_test: bool = False, settings_smoke_test: bool = False) -> None:
        if settings_smoke_test:
            application_id = "local.james.SpaceWeatherMonitor.SettingsSmoke"
        elif shutdown_smoke_test:
            application_id = "local.james.SpaceWeatherMonitor.ShutdownSmoke"
        else:
            application_id = "local.james.SpaceWeatherMonitor"
        super().__init__(application_id=application_id)
        self._shutdown_smoke_test = shutdown_smoke_test
        self._settings_smoke_test = settings_smoke_test
        self._smoke_test_scheduled = False
        self._settings_smoke_test_passed = False
        self._settings_dialog: SettingsDialog | None = None
        self._signal_source_ids: dict[int, int] = {}

    @property
    def settings_smoke_test_passed(self) -> bool:
        return self._settings_smoke_test_passed

    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        quit_action = Gio.SimpleAction.new("quit", None)
        quit_action.connect("activate", self._on_quit_action)
        self.add_action(quit_action)
        self.set_accels_for_action("app.quit", ["<Primary>q"])

        if hasattr(GLib, "unix_signal_add"):
            for signum in (signal.SIGINT, signal.SIGTERM):
                source_id = GLib.unix_signal_add(
                    GLib.PRIORITY_DEFAULT,
                    signum,
                    self._on_unix_signal,
                    signum,
                )
                self._signal_source_ids[signum] = source_id

    def do_activate(self) -> None:
        window = self.props.active_window
        if window is None:
            window = MonitorWindow(self, start_monitoring=not self._settings_smoke_test)
        window.present()
        if self._shutdown_smoke_test and not self._smoke_test_scheduled:
            self._smoke_test_scheduled = True
            print("SHUTDOWN_SMOKE_TEST=WINDOW_STARTED", flush=True)
            GLib.timeout_add_seconds(2, self._run_shutdown_smoke_test)
        elif self._settings_smoke_test and not self._smoke_test_scheduled:
            self._smoke_test_scheduled = True
            print("SETTINGS_SMOKE_TEST=WINDOW_STARTED", flush=True)
            GLib.timeout_add(250, self._open_settings_smoke_test)

    def _on_quit_action(self, *_args) -> None:
        self.request_quit()

    def _on_unix_signal(self, signum: int) -> bool:
        self._signal_source_ids.pop(signum, None)
        print(f"SHUTDOWN_SIGNAL={signal.Signals(signum).name}", flush=True)
        self.request_quit()
        return False

    def _run_shutdown_smoke_test(self) -> bool:
        print("SHUTDOWN_SMOKE_TEST=REQUEST_CLOSE", flush=True)
        self.request_quit()
        return False

    def _open_settings_smoke_test(self) -> bool:
        window = self.props.active_window
        if not isinstance(window, MonitorWindow):
            print("SETTINGS_SMOKE_TEST=FAIL no monitor window", flush=True)
            self.request_quit()
            return False
        dialog = SettingsDialog(window, window.config)
        self._settings_dialog = dialog
        dialog.show()
        print("SETTINGS_SMOKE_TEST=DIALOG_OPENED", flush=True)
        GLib.timeout_add(300, self._exercise_settings_smoke_test)
        return False

    def _exercise_settings_smoke_test(self) -> bool:
        window = self.props.active_window
        dialog = self._settings_dialog
        if not isinstance(window, MonitorWindow) or dialog is None:
            print("SETTINGS_SMOKE_TEST=FAIL missing dialog", flush=True)
            self.request_quit()
            return False
        expected = {
            "visual_threshold": 3.0,
            "notifications_enabled": False,
            "notification_threshold": 4.0,
            "speech_enabled": True,
            "speech_threshold": 5.0,
            "speech_rate": 20,
            "sound_enabled": True,
            "official_watch_notifications": True,
            "official_message_speech": True,
            "always_on_top": False,
            "launch_minimized": True,
            "quiet_hours_enabled": True,
            "quiet_hours_start": "21:30",
            "quiet_hours_end": "06:15",
            "quiet_suppresses_notifications": True,
            "quiet_suppresses_speech": False,
            "poll_interval_seconds": 90,
            "network_timeout_seconds": 15,
            "stale_after_minutes": 12,
            "fallback_stale_after_minutes": 420,
        }
        try:
            for key, value in expected.items():
                control = dialog.controls[key]
                if isinstance(control, Gtk.SpinButton):
                    control.set_value(float(value))
                elif isinstance(control, Gtk.ComboBoxText):
                    control.set_active_id(str(int(float(value))))
                elif isinstance(control, Gtk.CheckButton):
                    control.set_active(bool(value))
                elif isinstance(control, Gtk.Entry):
                    control.set_text(str(value))
                else:
                    raise TypeError(f"unsupported control for {key}: {type(control).__name__}")
                if not control.get_sensitive():
                    raise AssertionError(f"{key} is insensitive")
            updated = dialog.result()
            for key, value in expected.items():
                if updated[key] != value:
                    raise AssertionError(f"{key}: expected {value!r}, got {updated[key]!r}")
            print("SETTINGS_SMOKE_TEST=CONTROLS_PASS", flush=True)
            window._apply_settings(updated)
            reloaded = load_config()
            for key, value in expected.items():
                if reloaded[key] != value:
                    raise AssertionError(f"reload {key}: expected {value!r}, got {reloaded[key]!r}")
            print("SETTINGS_SMOKE_TEST=PERSISTENCE_PASS", flush=True)
            self._settings_smoke_test_passed = True
        except Exception as exc:
            print(f"SETTINGS_SMOKE_TEST=FAIL {type(exc).__name__}: {exc}", flush=True)
        finally:
            dialog.destroy()
            self._settings_dialog = None
            self.request_quit()
        return False

    def request_quit(self) -> None:
        windows = list(self.get_windows())
        if windows:
            for window in windows:
                if isinstance(window, MonitorWindow):
                    window.request_shutdown()
                else:
                    window.destroy()
        else:
            self.quit()

    def do_shutdown(self) -> None:
        for source_id in self._signal_source_ids.values():
            try:
                GLib.source_remove(source_id)
            except (TypeError, ValueError):
                pass
        self._signal_source_ids.clear()
        if self._shutdown_smoke_test:
            print("SHUTDOWN_SMOKE_TEST=PASS", flush=True)
        if self._settings_smoke_test and self._settings_smoke_test_passed:
            print("SETTINGS_SMOKE_TEST=PASS", flush=True)
        Gtk.Application.do_shutdown(self)
