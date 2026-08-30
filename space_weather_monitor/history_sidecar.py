from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from .appearance import AppearanceState, build_appearance_state
from .history_reader import (
    AUTHORITY_REVISION,
    HistoricalKpRecord,
    HistoryReadResult,
    read_history,
)
from .history_visualization import (
    ALL_HISTORY_VIEW,
    DEFAULT_HISTORY_PRESET,
    HISTORY_PRESETS,
    HISTORY_VIEW_OPTIONS,
    MARKER_DIAMOND,
    MARKER_SOLID,
    HistoryPlotPoint,
    HistoryVisualizationState,
    build_history_visualization,
    history_preset_available,
    viewport_end_for_start,
)


def _css(appearance: AppearanceState) -> bytes:
    return f"""
window {{ background-color: {appearance.window_background}; color: {appearance.foreground}; }}
label {{ color: {appearance.foreground}; }}
.history-root {{ padding: 16px; }}
.history-title {{ font-size: 24px; font-weight: bold; }}
.history-subtitle {{ color: {appearance.secondary_foreground}; }}
.history-integrity {{ color: #ffd166; }}
.history-details {{
  background-color: {appearance.card_background};
  border: 1px solid {appearance.border};
  border-radius: 8px;
  padding: 12px;
}}
treeview {{ background-color: {appearance.inset_background}; color: {appearance.foreground}; }}
treeview:selected {{ background-color: {appearance.focus_accent}; color: {appearance.window_background}; }}
""".encode("ascii")


def _disposition_text(record: HistoricalKpRecord) -> str:
    if record.record_disposition == AUTHORITY_REVISION:
        return "Authority revision"
    return "New observation"


def _source_text(record: HistoricalKpRecord) -> str:
    if record.source_kind == "minute_only":
        return "Minute-only · provisional"
    return " ".join(record.source_kind.split("_"))


def _period_text(record: HistoricalKpRecord) -> str:
    if record.source_kind == "minute_only":
        return "provisional minute-only"
    if record.period_hours is None:
        return "period unavailable"
    return f"{record.period_hours}-hour period"


def _marker_bounds(
    marker_shape: str,
    center_x: float,
    center_y: float,
) -> tuple[float, float, float, float]:
    """Return concentric bounds with circles visible behind diamonds."""
    radius = 5.0 if marker_shape == MARKER_DIAMOND else 8.0
    return (
        center_x - radius,
        center_y - radius,
        center_x + radius,
        center_y + radius,
    )


def _format_available_history_span(
    start_utc: datetime | None,
    end_utc: datetime | None,
) -> str:
    if start_utc is None or end_utc is None:
        return "Available history: none"

    total_seconds = max(
        0,
        int((end_utc - start_utc).total_seconds()),
    )

    days, remainder = divmod(total_seconds, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes = remainder // 60

    parts: list[str] = []

    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append("0h")

    return "Available history: " + " ".join(parts)


class HistorySidecarWindow(Gtk.ApplicationWindow):
    """Read-only chart and journal-order evidence for historical facts."""

    def __init__(
        self,
        application: Gtk.Application,
        history_path: Path | None = None,
    ) -> None:
        super().__init__(application=application, title="Kp History")
        self.history_path = history_path
        self.result = read_history(history_path)
        self.selected_preset = (
            DEFAULT_HISTORY_PRESET
            if self._preset_available(DEFAULT_HISTORY_PRESET)
            else ALL_HISTORY_VIEW
        )
        self.viewport_end_utc = self._latest_observation_time()
        self.visualization_state = build_history_visualization(
            self.result.records,
            preset=self.selected_preset,
            viewport_end_utc=self.viewport_end_utc,
        )
        self._updating_time_adjustment = False
        self._updating_preset_combo = False
        self.appearance = build_appearance_state({})

        self.set_default_size(960, 760)
        self.set_size_request(680, 540)
        self.set_resizable(True)

        self._apply_appearance()
        self._build_content()

    def _apply_appearance(self) -> None:
        screen = Gdk.Screen.get_default()
        if screen is None:
            return
        provider = Gtk.CssProvider()
        provider.load_from_data(_css(self.appearance))
        Gtk.StyleContext.add_provider_for_screen(
            screen,
            provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )
        self._css_provider = provider

    @staticmethod
    def _label(text: str = "", *, style: str | None = None) -> Gtk.Label:
        label = Gtk.Label(label=text, xalign=0, yalign=0)
        label.set_line_wrap(True)
        label.set_selectable(True)
        if style is not None:
            label.get_style_context().add_class(style)
        return label

    def _build_content(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.get_style_context().add_class("history-root")
        self.add(root)

        title = self._label("Kp accepted-authority history", style="history-title")
        root.pack_start(title, False, False, 0)
        path_label = self._label(
            f"Read-only journal: {self.result.path}",
            style="history-subtitle",
        )
        root.pack_start(path_label, False, False, 0)

        integrity_text = self._integrity_text(self.result)
        self.integrity_label = self._label(
            integrity_text,
            style="history-integrity" if integrity_text else "history-subtitle",
        )
        root.pack_start(self.integrity_label, False, False, 0)

        controls = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL,
            spacing=8,
        )
        controls.pack_start(
            Gtk.Label(label="View:", xalign=0),
            False,
            False,
            0,
        )

        self.preset_store = Gtk.ListStore(str, bool)
        for option in HISTORY_VIEW_OPTIONS:
            self.preset_store.append(
                [
                    option,
                    self._view_option_available(option),
                ]
            )

        self.preset_combo = Gtk.ComboBox.new_with_model(
            self.preset_store
        )
        preset_renderer = Gtk.CellRendererText()
        self.preset_combo.pack_start(
            preset_renderer,
            True,
        )
        self.preset_combo.add_attribute(
            preset_renderer,
            "text",
            0,
        )
        self.preset_combo.add_attribute(
            preset_renderer,
            "sensitive",
            1,
        )
        self.preset_combo.set_active(
            HISTORY_VIEW_OPTIONS.index(self.selected_preset)
        )
        self.preset_combo.connect(
            "changed",
            self._on_preset_changed,
        )
        controls.pack_start(
            self.preset_combo,
            False,
            False,
            0,
        )

        self.latest_button = Gtk.Button(label="Latest")
        self.latest_button.connect(
            "clicked",
            self._on_latest_clicked,
        )
        controls.pack_start(
            self.latest_button,
            False,
            False,
            0,
        )

        self.available_history_label = Gtk.Label(
            label=_format_available_history_span(
                self._earliest_observation_time(),
                self._latest_observation_time(),
            ),
            xalign=0,
        )
        controls.pack_start(
            self.available_history_label,
            False,
            False,
            8,
        )

        root.pack_start(controls, False, False, 0)

        chart_frame = Gtk.Frame(label="Chronological factual Kp (UTC)")
        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(-1, 220)
        self.chart.set_hexpand(True)
        self.chart.connect("draw", self._draw_history_chart)
        chart_frame.add(self.chart)
        root.pack_start(chart_frame, False, True, 0)

        self.time_adjustment = Gtk.Adjustment.new(
            0.0,
            0.0,
            1.0,
            1.0,
            1.0,
            0.0,
        )
        self.time_adjustment.connect(
            "value-changed",
            self._on_time_adjustment_changed,
        )
        self.time_scrollbar = Gtk.Scrollbar.new(
            Gtk.Orientation.HORIZONTAL,
            self.time_adjustment,
        )
        self.time_scrollbar.set_hexpand(True)
        root.pack_start(
            self.time_scrollbar,
            False,
            True,
            0,
        )
        self._configure_time_navigation()

        legend = self._label(
            "Markers: filled circle = accepted observation · "
            "diamond = authority revision · hollow = minute-only. "
            "Shape and fill combine when both facts apply.",
            style="history-subtitle",
        )
        root.pack_start(legend, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str, str, str, int)
        for index, record in enumerate(self.result.records):
            self.store.append(
                (
                    record.observation_time_utc.isoformat(),
                    _disposition_text(record),
                    f"{record.kp:.2f}",
                    str(record.kp_class),
                    record.g_label,
                    _source_text(record),
                    index,
                )
            )

        self.tree = Gtk.TreeView(model=self.store)
        self.tree.set_headers_visible(True)
        for heading, model_column in (
            ("Observation (UTC)", 0),
            ("Journal fact", 1),
            ("Kp", 2),
            ("Stored class", 3),
            ("Stored G scale", 4),
            ("Source kind", 5),
        ):
            renderer = Gtk.CellRendererText()
            column = Gtk.TreeViewColumn(heading, renderer, text=model_column)
            column.set_resizable(True)
            self.tree.append_column(column)

        selection = self.tree.get_selection()
        selection.connect("changed", self._on_selection_changed)

        scroller = Gtk.ScrolledWindow()
        scroller.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        scroller.set_hexpand(True)
        scroller.set_vexpand(True)
        scroller.add(self.tree)
        root.pack_start(scroller, True, True, 0)

        self.details = self._label(style="history-details")
        root.pack_start(self.details, False, False, 0)

        if self.result.records:
            selection.select_path(Gtk.TreePath.new_from_indices([0]))
        else:
            self.details.set_text(
                "No complete supported history records are available."
            )

    def _earliest_observation_time(self) -> datetime | None:
        if not self.result.records:
            return None
        return min(
            record.observation_time_utc
            for record in self.result.records
        )

    def _latest_observation_time(self) -> datetime | None:
        if not self.result.records:
            return None
        return max(
            record.observation_time_utc
            for record in self.result.records
        )

    def _preset_available(self, preset: str) -> bool:
        earliest = self._earliest_observation_time()
        latest = self._latest_observation_time()

        if earliest is None or latest is None:
            return False

        return history_preset_available(
            earliest,
            latest,
            preset,
        )

    def _view_option_available(self, option: str) -> bool:
        if option == ALL_HISTORY_VIEW:
            return bool(self.result.records)
        return self._preset_available(option)

    def _set_active_preset(self, preset: str) -> None:
        self._updating_preset_combo = True
        try:
            self.preset_combo.set_active(
                HISTORY_VIEW_OPTIONS.index(preset)
            )
        finally:
            self._updating_preset_combo = False

    def _refresh_visualization(self) -> None:
        self.visualization_state = build_history_visualization(
            self.result.records,
            preset=self.selected_preset,
            viewport_end_utc=self.viewport_end_utc,
        )
        if hasattr(self, "chart"):
            self.chart.queue_draw()

    def _configure_time_navigation(self) -> None:
        earliest = self._earliest_observation_time()
        latest = self._latest_observation_time()

        if hasattr(self, "available_history_label"):
            self.available_history_label.set_text(
                _format_available_history_span(
                    earliest,
                    latest,
                )
            )

        self._updating_time_adjustment = True
        try:
            if earliest is None or latest is None:
                self.viewport_end_utc = None
                self.time_adjustment.configure(
                    0.0,
                    0.0,
                    1.0,
                    1.0,
                    1.0,
                    0.0,
                )
                self.time_scrollbar.set_sensitive(False)
                self.latest_button.set_sensitive(False)
                return

            if self.selected_preset == ALL_HISTORY_VIEW:
                self.viewport_end_utc = latest
                value = latest.timestamp()
                self.time_adjustment.configure(
                    value,
                    value,
                    value + 1.0,
                    1.0,
                    1.0,
                    0.0,
                )
                self.time_scrollbar.set_sensitive(False)
                self.latest_button.set_sensitive(False)
                return

            if not self._preset_available(self.selected_preset):
                self.selected_preset = ALL_HISTORY_VIEW
                self._set_active_preset(ALL_HISTORY_VIEW)
                self.viewport_end_utc = latest
                value = latest.timestamp()
                self.time_adjustment.configure(
                    value,
                    value,
                    value + 1.0,
                    1.0,
                    1.0,
                    0.0,
                )
                self.time_scrollbar.set_sensitive(False)
                self.latest_button.set_sensitive(False)
                return

            minimum_end = viewport_end_for_start(
                earliest,
                self.selected_preset,
            )

            current = self.viewport_end_utc or latest

            if current > latest:
                current = latest
            if current < minimum_end:
                current = minimum_end

            lower = minimum_end.timestamp()
            upper = latest.timestamp()
            value = current.timestamp()

            if minimum_end == latest:
                self.viewport_end_utc = latest
                self.time_adjustment.configure(
                    value,
                    value,
                    value + 1.0,
                    1.0,
                    1.0,
                    0.0,
                )
                self.time_scrollbar.set_sensitive(False)
                self.latest_button.set_sensitive(False)
                return

            span = upper - lower

            self.viewport_end_utc = current
            self.time_adjustment.configure(
                value,
                lower,
                upper,
                3.0 * 3600.0,
                max(3.0 * 3600.0, span / 10.0),
                0.0,
            )
            self.time_scrollbar.set_sensitive(True)
            self.latest_button.set_sensitive(True)
        finally:
            self._updating_time_adjustment = False

    def _on_preset_changed(
        self,
        combo: Gtk.ComboBox,
    ) -> None:
        if self._updating_preset_combo:
            return

        tree_iter = combo.get_active_iter()
        if tree_iter is None:
            return

        model = combo.get_model()
        option = model.get_value(tree_iter, 0)
        available = bool(model.get_value(tree_iter, 1))

        if not available:
            self._set_active_preset(self.selected_preset)
            return

        self.selected_preset = option

        if option == ALL_HISTORY_VIEW:
            self.viewport_end_utc = self._latest_observation_time()

        self._configure_time_navigation()
        self._refresh_visualization()

    def _on_latest_clicked(self, _button: Gtk.Button) -> None:
        latest = self._latest_observation_time()
        if latest is None:
            return

        self.viewport_end_utc = latest
        self._configure_time_navigation()
        self._refresh_visualization()

    def _on_time_adjustment_changed(
        self,
        adjustment: Gtk.Adjustment,
    ) -> None:
        if self._updating_time_adjustment:
            return
        if not self.result.records:
            return
        if self.selected_preset == ALL_HISTORY_VIEW:
            return

        self.viewport_end_utc = datetime.fromtimestamp(
            adjustment.get_value(),
            tz=timezone.utc,
        )
        self._refresh_visualization()

    @staticmethod
    def _set_draw_color(context, color: str) -> None:
        parsed = Gdk.RGBA()
        if not parsed.parse(color):
            parsed.parse("#ffffff")
        context.set_source_rgba(
            parsed.red,
            parsed.green,
            parsed.blue,
            parsed.alpha,
        )

    @staticmethod
    def _plot_position(
        point: HistoryPlotPoint,
        left: float,
        top: float,
        plot_width: float,
        plot_height: float,
    ) -> tuple[float, float]:
        return (
            left + point.normalized_x * plot_width,
            top + (1.0 - point.normalized_y) * plot_height,
        )

    def _draw_marker(
        self,
        context,
        point: HistoryPlotPoint,
        x: float,
        y: float,
    ) -> None:
        left, top, right, bottom = _marker_bounds(point.marker_shape, x, y)
        radius = (right - left) / 2.0
        context.new_path()
        if point.marker_shape == MARKER_DIAMOND:
            context.move_to(x, top)
            context.line_to(right, y)
            context.line_to(x, bottom)
            context.line_to(left, y)
            context.close_path()
        else:
            context.arc(x, y, radius, 0.0, 6.283185307179586)

        if point.marker_fill == MARKER_SOLID:
            self._set_draw_color(context, self.appearance.focus_accent)
        else:
            self._set_draw_color(context, self.appearance.card_background)
        context.fill_preserve()
        self._set_draw_color(context, self.appearance.foreground)
        context.set_line_width(2.0)
        context.stroke()

    def _draw_history_chart(self, widget, context) -> bool:
        state: HistoryVisualizationState = self.visualization_state
        allocation = widget.get_allocation()
        width = float(allocation.width)
        height = float(allocation.height)

        self._set_draw_color(context, self.appearance.card_background)
        context.rectangle(0.0, 0.0, width, height)
        context.fill()

        if state.is_empty:
            self._set_draw_color(context, self.appearance.secondary_foreground)
            context.select_font_face("Sans", 0, 0)
            context.set_font_size(13.0)
            context.move_to(24.0, max(32.0, height / 2.0))
            context.show_text(state.empty_message)
            return False

        left = 58.0
        right = 18.0
        top = 18.0
        bottom = 38.0
        plot_width = max(1.0, width - left - right)
        plot_height = max(1.0, height - top - bottom)

        self._set_draw_color(context, self.appearance.border)
        context.set_line_width(1.0)
        context.rectangle(left, top, plot_width, plot_height)
        context.stroke()

        self._set_draw_color(context, self.appearance.secondary_foreground)
        context.select_font_face("Sans", 0, 0)
        context.set_font_size(11.0)
        context.move_to(8.0, top + 10.0)
        context.show_text(f"{state.kp_scale_max:g}")
        context.move_to(8.0, top + plot_height)
        context.show_text(f"{state.kp_scale_min:g}")

        start_text = state.viewport_start_utc.strftime("%Y-%m-%d %H:%M")
        end_text = state.viewport_end_utc.strftime("%Y-%m-%d %H:%M")
        context.move_to(left, height - 10.0)
        context.show_text(start_text)
        context.move_to(max(left, left + plot_width - 105.0), height - 10.0)
        context.show_text(end_text)

        self._set_draw_color(context, self.appearance.focus_accent)
        context.set_line_width(1.5)
        for segment in state.segments:
            start_x, start_y = self._plot_position(
                segment.start,
                left,
                top,
                plot_width,
                plot_height,
            )
            end_x, end_y = self._plot_position(
                segment.end,
                left,
                top,
                plot_width,
                plot_height,
            )
            context.move_to(start_x, start_y)
            context.line_to(end_x, end_y)
            context.stroke()

        for point in state.points:
            x, y = self._plot_position(
                point,
                left,
                top,
                plot_width,
                plot_height,
            )
            self._draw_marker(context, point, x, y)

        return False

    @staticmethod
    def _integrity_text(result: HistoryReadResult) -> str:
        if result.read_error is not None:
            return f"Journal could not be read: {result.read_error}"
        ignored = (
            result.malformed_record_count
            + result.unsupported_record_count
            + result.incomplete_final_line_count
        )
        if ignored == 0:
            return f"{len(result.records)} record(s) · journal order"
        return (
            f"{len(result.records)} record(s) · journal order · ignored "
            f"{result.malformed_record_count} malformed, "
            f"{result.unsupported_record_count} unsupported, "
            f"{result.incomplete_final_line_count} incomplete final line"
        )

    def _on_selection_changed(self, selection: Gtk.TreeSelection) -> None:
        model, tree_iter = selection.get_selected()
        if tree_iter is None:
            return
        record_index = model.get_value(tree_iter, 6)
        record = self.result.records[record_index]
        period = _period_text(record)
        threshold_text = (
            "yes" if record.drives_threshold_alerts else "no"
        )
        self.details.set_text(
            f"{_disposition_text(record)} · {period}\n"
            f"Accepted check: {record.check_completed_at_utc.isoformat()}\n"
            f"Snapshot fetched: {record.snapshot_fetched_at_utc.isoformat()}\n"
            f"Provenance: {record.source_label}\n"
            f"Source URL: {record.source_url}\n"
            f"Stored threshold-alert eligibility: {threshold_text}"
        )


class HistorySidecarApplication(Gtk.Application):
    """Standalone GTK application that depends only on persisted history."""

    def __init__(self, history_path: Path | None = None) -> None:
        super().__init__(
            application_id="org.spaceweathermonitor.KpHistory",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.history_path = history_path
        self.window: HistorySidecarWindow | None = None

    def do_activate(self) -> None:
        if self.window is None:
            self.window = HistorySidecarWindow(self, self.history_path)
        self.window.show_all()
        self.window.present()


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description="Read-only Kp history viewer")
    parser.add_argument(
        "--history",
        type=Path,
        help="read an explicitly supplied JSONL journal",
    )
    options = parser.parse_args(arguments)
    application = HistorySidecarApplication(history_path=options.history)
    return int(application.run(["kp-history-sidecar"]))


if __name__ == "__main__":
    raise SystemExit(main())
