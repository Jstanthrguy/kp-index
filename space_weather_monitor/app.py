from __future__ import annotations

import signal
import sys
import threading
from time import monotonic
from datetime import datetime, timedelta
from typing import Any

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk, Pango  # noqa: E402

from .appearance import (
    APPEARANCE_PALETTE_KEY,
    GRADIENT_CHOICES,
    HERO_GRADIENT_STRENGTH_KEY,
    PALETTE_CHOICES,
    REDUCED_VISUAL_EFFECTS_KEY,
    build_appearance_state,
)
from .autostart import synchronize_autostart
from .config import load_config, save_config
from .history import KpHistoryJournal
from .landing_page import build_landing_page_state
from .landing_page_view import LandingPageView
from .models import GeomagneticOutlookDay, SpaceWeatherSnapshot
from .noaa_client import NoaaClient, active_warning_max, forecast_max, observed_max
from .operational_outputs import FAILURE_STATUSES
from .panel import PanelAdapter
from .util import kp_to_g_level, parse_noaa_datetime, utc_now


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
        self._choice_keys: set[str] = set()
        self._dirty = False

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_border_width(10)
        self.get_content_area().add(outer)

        self.notebook = Gtk.Notebook()
        self.notebook.set_hexpand(True)
        self.notebook.set_vexpand(True)
        outer.pack_start(self.notebook, True, True, 0)

        alerts_grid = self._new_tab(self.notebook, "Alerts")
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

        messages_grid = self._new_tab(self.notebook, "NOAA Messages")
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

        appearance_grid = self._new_tab(self.notebook, "Appearance")
        row = 0
        row = self._choice(
            appearance_grid,
            row,
            "Palette",
            APPEARANCE_PALETTE_KEY,
            PALETTE_CHOICES,
        )
        row = self._choice(
            appearance_grid,
            row,
            "Hero gradient",
            HERO_GRADIENT_STRENGTH_KEY,
            GRADIENT_CHOICES,
        )
        self._check(
            appearance_grid,
            row,
            "Reduced visual effects (use a flat hero surface)",
            REDUCED_VISUAL_EFFECTS_KEY,
        )

        behavior_grid = self._new_tab(self.notebook, "Behavior")
        row = 0
        row = self._section(behavior_grid, row, "Window")
        row = self._check(behavior_grid, row, "Keep window above other windows", "always_on_top")
        row = self._section(behavior_grid, row, "Startup")
        row = self._check(
            behavior_grid,
            row,
            "Start Kp Index automatically when I log in",
            "autostart_enabled",
        )
        row = self._check(
            behavior_grid,
            row,
            "Start hidden in panel",
            "start_hidden_in_panel",
        )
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

    def _choice(
        self,
        grid: Gtk.Grid,
        row: int,
        label: str,
        key: str,
        choices: tuple[tuple[str, str], ...],
    ) -> int:
        self._label(grid, row, label)
        control = Gtk.ComboBoxText()
        for value, display in choices:
            control.append(value, display)
        control.set_active_id(str(self._config[key]))
        control.set_hexpand(True)
        self._make_editable(control)
        self._choice_keys.add(key)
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
                    raise ValueError(f"{key} has no selected value")
                result[key] = active if key in self._choice_keys else float(active)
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
        display = parent.get_display()
        parent_window = parent.get_window()
        monitor = display.get_monitor_at_window(parent_window) if parent_window is not None else display.get_primary_monitor()
        if monitor is None:
            monitor = display.get_monitor(0)
        workarea = monitor.get_workarea() if monitor is not None else None
        width = min(640, max(320, workarea.width - 48)) if workarea is not None else 640
        height_limit = max(180, workarea.height - 96) if workarea is not None else 620
        self.set_resizable(True)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=16)
        scroller.add(outer)
        self.get_content_area().pack_start(scroller, True, True, 0)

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
        message = Gtk.Label(xalign=0, yalign=0, margin=10)
        message.set_selectable(True)
        message.set_line_wrap(True)
        message.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        if snapshot.alerts:
            message.set_text(snapshot.alerts[0].message)
        else:
            message.set_text("No current geomagnetic message was available.")
        message_frame.add(message)
        outer.pack_start(message_frame, False, False, 0)

        # Measure wrapped content before mapping the dialog. A single expanding
        # viewport handles exceptionally long messages and smaller displays.
        outer.show_all()
        _minimum, natural_height = outer.get_preferred_height_for_width(max(1, width - 32))
        self.set_default_size(width, min(height_limit, max(260, natural_height + 64)))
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
    def __init__(self, application: Gtk.Application, start_monitoring: bool = True,
                 *, output_factory=None) -> None:
        if not callable(output_factory):
            raise RuntimeError("Qualified operational output factory required")
        super().__init__(application=application, title="Space Weather Monitor")
        self.set_default_size(640, 700)
        self.set_size_request(480, 520)
        self.set_resizable(True)

        self.config = load_config()
        self.appearance_state = build_appearance_state(self.config)
        self.client = NoaaClient(int(self.config["network_timeout_seconds"]))
        self.outputs = output_factory(self.config)
        self._application_owner = application
        self.history = KpHistoryJournal()
        self.snapshot: SpaceWeatherSnapshot | None = None
        self.last_check_completed_at_utc: datetime | None = None
        self._retained_output_failures: tuple[str, ...] = ()
        self._poll_in_progress = False
        self._manual_refresh_in_progress = False
        self._monitoring_paused = False
        self._closing = False
        self._timer_id: int | None = None
        self._status_timer_id: int | None = None
        self._initial_refresh_id: int | None = None
        self._output_timer_id: int | None = None
        self._shutdown_deadline: float | None = None
        self._shutdown_finished = False
        self._window_destroyed = False
        self._manual_pending = {}
        self._manual_error_dialog = None
        self._poll_thread: threading.Thread | None = None
        self._start_monitoring = bool(start_monitoring)
        self._smoke_mode = not self._start_monitoring

        self.connect("delete-event", self._on_delete_event)
        self.connect("destroy", self._on_destroy)
        self.connect("window-state-event", self._on_window_state_event)
        self.set_keep_above(bool(self.config.get("always_on_top", True)))
        self._build_ui()
        self._panel = PanelAdapter(
            on_open=self.present_existing,
            on_toggle_pause=self._toggle_monitoring_pause,
            on_check_now=self._manual_refresh,
            on_open_history=self._open_history_viewer,
            on_quit=self._quit_from_panel,
        )
        self.outputs.start()
        self._schedule_output_timer()
        self._update_mute_button()
        if self._start_monitoring:
            self._schedule_timer()
            self._schedule_status_timer()
            self._initial_refresh_id = GLib.idle_add(self._initial_refresh)

    def _build_ui(self) -> None:
        self.landing_page_view = LandingPageView(
            self.get_screen(),
            self.appearance_state,
        )
        self.add(self.landing_page_view.root)

        self.refresh_button = self.landing_page_view.refresh_button
        self.refresh_button.connect("clicked", self._manual_refresh)
        self.landing_page_view.details_button.connect("clicked", self._open_details)
        self.landing_page_view.settings_button.connect("clicked", self._open_settings)
        self.mute_button = self.landing_page_view.mute_button
        self.mute_button.connect("clicked", self._toggle_mute)
        self.landing_page_view.notification_test_item.connect(
            "activate",
            self._test_notification,
        )
        self.landing_page_view.speech_test_item.connect(
            "activate",
            self._test_speech,
        )

    def _schedule_timer(self) -> None:
        self._remove_source("_timer_id")
        if not self._closing and not self._monitoring_paused:
            self._timer_id = GLib.timeout_add_seconds(
                int(self.config["poll_interval_seconds"]),
                self._poll_timer_tick,
            )

    def _schedule_status_timer(self) -> None:
        if self._closing or self._status_timer_id is not None:
            return
        self._status_timer_id = GLib.timeout_add_seconds(
            1,
            self._status_timer_tick,
        )

    def _schedule_output_timer(self) -> None:
        if self._output_timer_id is None and not self._shutdown_finished:
            self._output_timer_id = GLib.timeout_add(50, self._output_tick)

    def _output_tick(self) -> bool:
        if self._shutdown_finished:
            self._output_timer_id = None
            return False
        self.outputs.pump()
        if self._closing:
            complete = self.outputs.shutdown_complete
            now = monotonic()
            if complete or now >= self._shutdown_deadline:
                self._output_timer_id = None
                self._finish_shutdown(complete and now <= self._shutdown_deadline
                                      and not self.outputs.shutdown_overrun)
                return False
            return True
        self._sync_output_health()
        self._collect_manual_results()
        return True

    def _sync_output_health(self) -> None:
        if self._closing:
            return
        failures = self.outputs.failures
        if failures != self._retained_output_failures:
            self._retained_output_failures = failures
            if self.snapshot is not None:
                self._render(self.snapshot, failures)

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
        if not self._closing and not self._monitoring_paused:
            self.refresh()
        return False

    def _poll_timer_tick(self) -> bool:
        if self._closing or self._monitoring_paused:
            self._timer_id = None
            return False
        self.refresh()
        return True

    def _status_timer_tick(self) -> bool:
        if self._closing:
            self._status_timer_id = None
            return False
        if (
            self.snapshot is not None
            and self.last_check_completed_at_utc is not None
        ):
            self._render(self.snapshot, self._retained_output_failures)
        return True

    def _manual_refresh(self, *_args) -> None:
        self.refresh(manual=True)

    def refresh(self, manual: bool = False) -> None:
        if (
            getattr(self, "_smoke_mode", False)
            or self._closing
            or self._poll_in_progress
            or (self._monitoring_paused and not manual)
        ):
            return
        self._poll_in_progress = True
        self._manual_refresh_in_progress = bool(manual)
        if manual:
            self.landing_page_view.set_refresh_in_progress(True)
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
        self.last_check_completed_at_utc = utc_now()
        self._poll_in_progress = False
        if self._manual_refresh_in_progress:
            self.landing_page_view.set_refresh_in_progress(False)
        self._manual_refresh_in_progress = False
        self.snapshot = snapshot
        plan = self.outputs.recognize(snapshot)
        self._retained_output_failures = self.outputs.failures
        self._render(snapshot, self._retained_output_failures)
        self._update_mute_button()

        history = getattr(self, "history", None)
        if history is not None:
            try:
                history.append_snapshot(snapshot, self.last_check_completed_at_utc)
            except Exception:
                # History is subordinate observational output and must never
                # impair the operational snapshot path.
                pass

        self.outputs.admit(plan)
        self._sync_output_health()
        return False

    def _render(
        self,
        snapshot: SpaceWeatherSnapshot,
        failures: tuple[str, ...],
    ) -> None:
        if self.last_check_completed_at_utc is None:
            return
        render_now = utc_now()
        local_tz = render_now.astimezone().tzinfo
        page_state = build_landing_page_state(
            snapshot,
            self.config,
            last_check_completed_at_utc=self.last_check_completed_at_utc,
            now=render_now,
            local_tz=local_tz,
            output_failures=failures,
        )
        self.landing_page_view.render(page_state)
        self._panel.update(
            kp_text=page_state.hero.value_text if page_state.hero.available else None,
            primary_color=page_state.hero.primary_color,
            health_text=page_state.data_health.text,
            paused=self._monitoring_paused,
        )

    def _on_delete_event(self, *_args) -> bool:
        if not self.hide_to_panel():
            self.request_shutdown()
        return True

    def _on_window_state_event(self, _window, event) -> bool:
        if (
            event.changed_mask & Gdk.WindowState.ICONIFIED
            and event.new_window_state & Gdk.WindowState.ICONIFIED
            and self._panel.is_usable()
        ):
            self.hide()
            return True
        return False

    def hide_to_panel(self) -> bool:
        if self._closing or not self._panel.is_usable():
            return False
        self.hide()
        return True

    def present_existing(self) -> None:
        if self._closing:
            return
        self.show_all()
        self.deiconify()
        self.present()

    def _open_history_viewer(self) -> None:
        if self._closing or getattr(self, "_smoke_mode", False):
            return
        app_info = Gio.DesktopAppInfo.new("kp-history-sidecar.desktop")
        if app_info is None:
            self._show_error(
                "Kp History Viewer could not be opened",
                "The installed Kp History Viewer desktop entry was not found.",
            )
            return
        try:
            launched = app_info.launch([], None)
        except GLib.Error as exc:
            self._show_error(
                "Kp History Viewer could not be opened",
                str(exc),
            )
            return
        if not launched:
            self._show_error(
                "Kp History Viewer could not be opened",
                "The desktop environment did not launch the installed viewer.",
            )

    def _quit_from_panel(self) -> None:
        application = self.get_application()
        if application is not None and hasattr(application, "request_quit"):
            application.request_quit()
        else:
            self.request_shutdown()

    def _toggle_monitoring_pause(self) -> None:
        if self._monitoring_paused:
            self.resume_monitoring()
        else:
            self.pause_monitoring()

    def pause_monitoring(self) -> None:
        if self._closing or self._monitoring_paused:
            return
        self._monitoring_paused = True
        self._remove_source("_initial_refresh_id")
        self._remove_source("_timer_id")
        self._panel.set_paused(True)

    def resume_monitoring(self) -> None:
        if self._closing or not self._monitoring_paused:
            return
        self._monitoring_paused = False
        if self._start_monitoring:
            self._schedule_timer()
        self._panel.set_paused(False)
        if not self._poll_in_progress:
            self.refresh()

    def _on_destroy(self, *_args) -> None:
        self._window_destroyed = True
        # Unexpected destruction must not abandon the output owner or use
        # destroyed widgets. Keep the application held until the bounded drain.
        if not self._shutdown_finished:
            self._prepare_shutdown()

    def _prepare_shutdown(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._shutdown_deadline = monotonic() + 5.0
        self._application_owner._output_shutdown_in_progress = True
        self._application_owner.hold()
        self._remove_source("_initial_refresh_id")
        self._remove_source("_timer_id")
        self._remove_source("_status_timer_id")
        self._manual_refresh_in_progress = False
        self._manual_pending.clear()
        if self._manual_error_dialog is not None:
            self._manual_error_dialog.destroy()
            self._manual_error_dialog = None
        self._panel.close()
        self.outputs.begin_shutdown(deadline=self._shutdown_deadline)
        self._schedule_output_timer()

    def request_shutdown(self) -> None:
        self._prepare_shutdown()

    def _finish_shutdown(self, complete: bool) -> None:
        if self._shutdown_finished:
            return
        self._shutdown_finished = True
        application = self._application_owner
        application._output_shutdown_passed = complete
        if not complete:
            print("Output shutdown retirement unconfirmed", file=sys.stderr, flush=True)
        if not self._window_destroyed:
            self.destroy()
        application._output_shutdown_in_progress = False
        application.release()
        application.quit()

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

    def _open_details(self, *_args) -> None:
        if self.snapshot is None:
            self._show_error("Details are not available yet", "The first NOAA refresh has not completed.")
            return
        dialog = DetailsDialog(self, self.snapshot, self.config)
        dialog.run()
        dialog.destroy()

    def _open_settings(self, *_args) -> None:
        if self._closing:
            return
        dialog = SettingsDialog(self, self.config)
        while True:
            response = dialog.run()
            if response not in (Gtk.ResponseType.APPLY, Gtk.ResponseType.OK) or self._closing:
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
        if self._closing:
            raise OSError("Application closing")
        previous_autostart = bool(self.config.get("autostart_enabled", False))
        requested_autostart = bool(updated.get("autostart_enabled", False))
        autostart_changed = requested_autostart != previous_autostart
        if autostart_changed:
            synchronize_autostart(requested_autostart)
        try:
            save_config(updated)
        except OSError as exc:
            if autostart_changed:
                try:
                    synchronize_autostart(previous_autostart)
                except OSError as rollback_exc:
                    raise OSError(
                        f"Settings were not saved ({exc}); login-startup rollback "
                        f"also failed ({rollback_exc})."
                    ) from exc
            raise
        self.config = load_config()
        self.appearance_state = build_appearance_state(self.config)
        self.landing_page_view.set_appearance(self.appearance_state)
        self.client = NoaaClient(int(self.config["network_timeout_seconds"]))
        self.outputs.update_config(self.config)
        self._sync_output_health()
        self.set_keep_above(bool(self.config.get("always_on_top", True)))
        if self._start_monitoring:
            self._schedule_timer()
        if self.snapshot is not None:
            self._render(self.snapshot, self._retained_output_failures)
            self._update_mute_button()

    def _toggle_mute(self, *_args) -> None:
        if self._closing:
            return
        now = utc_now()
        state = self.outputs.state
        muted_until = state.get("muted_until")
        currently_muted = False
        if muted_until:
            try:
                currently_muted = now < parse_noaa_datetime(str(muted_until))
            except ValueError:
                pass
        state["muted_until"] = None if currently_muted else (now + timedelta(hours=1)).isoformat()
        self.outputs.persist_recognition(state, revision=self.outputs.revision)
        self._update_mute_button()
        self._sync_output_health()

    def _update_mute_button(self) -> None:
        muted_until = self.outputs.state.get("muted_until")
        if muted_until:
            try:
                until = parse_noaa_datetime(str(muted_until))
                if utc_now() < until:
                    self.landing_page_view.set_mute_label(
                        f"Muted until {until.astimezone().strftime('%H:%M')}"
                    )
                    return
            except ValueError:
                pass
        self.landing_page_view.set_mute_label("Mute 1 hour")

    def _test_notification(self, *_args) -> None:
        self._submit_manual("notification")

    def _test_speech(self, *_args) -> None:
        self._submit_manual("speech")

    def _submit_manual(self, channel: str) -> None:
        if self._closing or getattr(self, "_smoke_mode", False):
            return
        self._collect_manual_results()
        identity = self.outputs.manual(channel)
        if identity is not None:
            self._manual_pending[identity] = channel
        self._collect_manual_results()
        self._sync_output_health()

    def _collect_manual_results(self) -> None:
        if self._closing:
            return
        for result in self.outputs.results:
            channel = self._manual_pending.pop(result.identity, None)
            if channel is not None and result.status in FAILURE_STATUSES | {"cancelled", "suppressed"}:
                self._show_manual_failure(f"{channel.capitalize()} test failed",
                                          result.diagnostic or result.status)

    def _show_manual_failure(self, title: str, detail: str) -> None:
        # One nonmodal error surface; no nested GTK loop or unbounded dialogs.
        if self._manual_error_dialog is not None:
            self._manual_error_dialog.destroy()
        message = Gtk.MessageDialog(
            transient_for=self, modal=False, destroy_with_parent=True,
            message_type=Gtk.MessageType.ERROR, buttons=Gtk.ButtonsType.CLOSE,
            text=title,
        )
        message.format_secondary_text(detail)
        message.connect("response", lambda dialog, _response: dialog.destroy())
        message.connect("destroy", self._manual_dialog_destroyed)
        self._manual_error_dialog = message
        message.show_all()

    def _manual_dialog_destroyed(self, dialog) -> None:
        if self._manual_error_dialog is dialog:
            self._manual_error_dialog = None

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
    def __init__(self, shutdown_smoke_test: bool = False, settings_smoke_test: bool = False,
                 *, output_factory=None) -> None:
        if settings_smoke_test:
            application_id = "local.james.SpaceWeatherMonitor.SettingsSmoke"
        elif shutdown_smoke_test:
            application_id = "local.james.SpaceWeatherMonitor.ShutdownSmoke"
        else:
            application_id = "local.james.SpaceWeatherMonitor"
        super().__init__(application_id=application_id)
        self._output_factory = output_factory
        self._output_shutdown_passed = False
        self._output_shutdown_in_progress = False
        self._shutdown_smoke_test = shutdown_smoke_test
        self._settings_smoke_test = settings_smoke_test
        self._smoke_test_scheduled = False
        self._settings_smoke_test_passed = False
        self._settings_dialog: SettingsDialog | None = None
        self._signal_source_ids: dict[int, int] = {}
        self._initial_visibility_source_id: int | None = None

    @property
    def settings_smoke_test_passed(self) -> bool:
        return self._settings_smoke_test_passed

    def run(self, argv=None):
        # Never forward activation to a pre-existing application, which
        # could be the nonparticipating legacy daily driver.
        if not callable(self._output_factory):
            print("Candidate startup blocked: qualified output bootstrap required",
                  file=sys.stderr, flush=True)
            return 2
        try:
            if not self.register(None) or self.get_is_remote():
                print("Candidate startup refused: application registration not local",
                      file=sys.stderr, flush=True)
                return 2
        except GLib.Error as exc:
            print(f"Candidate registration failed: {exc}", file=sys.stderr, flush=True)
            return 2
        result = super().run(argv)
        return result if result != 0 or self._output_shutdown_passed else 1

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
        if self._output_shutdown_in_progress:
            return
        if not callable(self._output_factory):
            self.quit()
            return
        window = next(
            (
                candidate
                for candidate in self.get_windows()
                if isinstance(candidate, MonitorWindow)
            ),
            None,
        )
        if window is None:
            try:
                window = MonitorWindow(
                    self, start_monitoring=not (self._settings_smoke_test or self._shutdown_smoke_test),
                    output_factory=self._output_factory)
            except Exception as exc:
                print(f"Candidate activation failed: {type(exc).__name__}: {exc}",
                      file=sys.stderr, flush=True)
                self.quit()
                return
            start_hidden = bool(window.config.get("start_hidden_in_panel", False))
            if start_hidden and not (
                self._shutdown_smoke_test or self._settings_smoke_test
            ):
                # At login the tray can exist before it is ready to embed icons.
                # Keep acquisition independent of this bounded visibility decision.
                self._initial_visibility_source_id = GLib.timeout_add(
                    250,
                    self._finish_initial_visibility,
                    window,
                    monotonic() + 15.0,
                )
            else:
                window.present_existing()
        else:
            window.present_existing()
        if self._shutdown_smoke_test and not self._smoke_test_scheduled:
            self._smoke_test_scheduled = True
            print("SHUTDOWN_SMOKE_TEST=WINDOW_STARTED", flush=True)
            GLib.timeout_add_seconds(2, self._run_shutdown_smoke_test)
        elif self._settings_smoke_test and not self._smoke_test_scheduled:
            self._smoke_test_scheduled = True
            print("SETTINGS_SMOKE_TEST=WINDOW_STARTED", flush=True)
            GLib.timeout_add(250, self._open_settings_smoke_test)

    def _finish_initial_visibility(self, window: MonitorWindow, deadline: float) -> bool:
        if window._closing or window.get_visible() or window._panel.is_usable():
            self._initial_visibility_source_id = None
            return False
        if monotonic() < deadline:
            return True
        self._initial_visibility_source_id = None
        window.present_existing()
        return False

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
            "autostart_enabled": False,
            "start_hidden_in_panel": True,
            "quiet_hours_enabled": True,
            "quiet_hours_start": "21:30",
            "quiet_hours_end": "06:15",
            "quiet_suppresses_notifications": True,
            "quiet_suppresses_speech": False,
            "poll_interval_seconds": 90,
            "network_timeout_seconds": 15,
            "stale_after_minutes": 12,
            "fallback_stale_after_minutes": 420,
            APPEARANCE_PALETTE_KEY: "low_light",
            HERO_GRADIENT_STRENGTH_KEY: "strong",
            REDUCED_VISUAL_EFFECTS_KEY: True,
        }
        try:
            tab_names = [
                dialog.notebook.get_tab_label_text(
                    dialog.notebook.get_nth_page(index)
                )
                for index in range(dialog.notebook.get_n_pages())
            ]
            if "Appearance" not in tab_names:
                raise AssertionError("Appearance tab is missing")
            for key in (
                APPEARANCE_PALETTE_KEY,
                HERO_GRADIENT_STRENGTH_KEY,
                REDUCED_VISUAL_EFFECTS_KEY,
            ):
                if key not in dialog.controls:
                    raise AssertionError(f"missing appearance control: {key}")
            for key, choices in (
                (APPEARANCE_PALETTE_KEY, PALETTE_CHOICES),
                (HERO_GRADIENT_STRENGTH_KEY, GRADIENT_CHOICES),
            ):
                control = dialog.controls[key]
                if not isinstance(control, Gtk.ComboBoxText):
                    raise TypeError(f"{key} is not a bounded selection")
                for value, _display in choices:
                    control.set_active_id(value)
                    if control.get_active_id() != value:
                        raise AssertionError(f"{key} cannot select {value}")
            reduced_control = dialog.controls[REDUCED_VISUAL_EFFECTS_KEY]
            if not isinstance(reduced_control, Gtk.CheckButton):
                raise TypeError("reduced visual effects is not a boolean control")
            reduced_control.set_active(False)
            reduced_control.set_active(True)
            for key, value in expected.items():
                control = dialog.controls[key]
                if isinstance(control, Gtk.SpinButton):
                    control.set_value(float(value))
                elif isinstance(control, Gtk.ComboBoxText):
                    if key in dialog._choice_keys:
                        control.set_active_id(str(value))
                    else:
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
            if window._poll_thread is not None or window._poll_in_progress:
                raise AssertionError("unexpected refresh before appearance Apply")
            window._apply_settings(updated)
            dialog.mark_applied(window.config)
            expected_appearance = build_appearance_state(expected)
            if window.appearance_state != expected_appearance:
                raise AssertionError("Apply did not activate appearance state")
            if window.landing_page_view.appearance_state != expected_appearance:
                raise AssertionError("Apply did not activate the existing view")
            if window._poll_thread is not None or window._poll_in_progress:
                raise AssertionError("appearance Apply triggered a network refresh")
            reloaded = load_config()
            for key, value in expected.items():
                if reloaded[key] != value:
                    raise AssertionError(f"reload {key}: expected {value!r}, got {reloaded[key]!r}")
            reopened = SettingsDialog(window, reloaded)
            try:
                for key in (
                    APPEARANCE_PALETTE_KEY,
                    HERO_GRADIENT_STRENGTH_KEY,
                ):
                    control = reopened.controls[key]
                    if not isinstance(control, Gtk.ComboBoxText):
                        raise TypeError(f"reopened {key} is not a selection")
                    if control.get_active_id() != expected[key]:
                        raise AssertionError(f"reopened {key} does not reflect saved value")
                control = reopened.controls[REDUCED_VISUAL_EFFECTS_KEY]
                if not isinstance(control, Gtk.CheckButton) or not control.get_active():
                    raise AssertionError("reopened reduced visual effects is not saved")
            finally:
                reopened.destroy()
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
        if self._output_shutdown_in_progress:
            return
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
        if self._initial_visibility_source_id is not None:
            try:
                GLib.source_remove(self._initial_visibility_source_id)
            except (TypeError, ValueError):
                pass
            self._initial_visibility_source_id = None
        for source_id in self._signal_source_ids.values():
            try:
                GLib.source_remove(source_id)
            except (TypeError, ValueError):
                pass
        self._signal_source_ids.clear()
        if self._shutdown_smoke_test and self._output_shutdown_passed:
            print("SHUTDOWN_SMOKE_TEST=PASS", flush=True)
        if self._settings_smoke_test and self._settings_smoke_test_passed and self._output_shutdown_passed:
            print("SETTINGS_SMOKE_TEST=PASS", flush=True)
        Gtk.Application.do_shutdown(self)
