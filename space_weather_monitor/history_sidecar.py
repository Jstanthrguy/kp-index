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
    history_axis_ticks,
    marker_scale,
    navigation_end,
    visible_journal_indices,
    SHORT_TERM_HISTORY_PRESETS,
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


def _configure_history_sort(store, records: Sequence[HistoricalKpRecord]) -> None:
    """Sort presentation rows only; journal index breaks equal-key ties."""
    def key(index: int, column: int):
        record = records[index]
        values = (
            record.observation_time_utc,
            _disposition_text(record),
            record.kp,
            record.kp_class,
            record.g_level,
            _source_text(record),
        )
        return values[column], index

    def compare(model, first, second, column):
        left = key(model.get_value(first, 6), column)
        right = key(model.get_value(second, 6), column)
        return (left > right) - (left < right)

    for column in range(6):
        store.set_sort_func(column, compare, column)
    store.set_sort_column_id(0, Gtk.SortType.DESCENDING)


def _marker_bounds(
    marker_shape: str,
    center_x: float,
    center_y: float,
    scale: float = 1.0,
) -> tuple[float, float, float, float]:
    """Return concentric bounds with circles visible behind diamonds."""
    radius = (5.0 if marker_shape == MARKER_DIAMOND else 8.0) * scale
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
        self.selected_preset = DEFAULT_HISTORY_PRESET
        self.viewport_end_utc = self._current_time_utc()
        self.navigation_anchor_utc = self.viewport_end_utc
        self.pages_back = 0
        self.visualization_state = build_history_visualization(
            self.result.records,
            preset=self.selected_preset,
            viewport_end_utc=self.viewport_end_utc,
        )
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

        self.previous_button = Gtk.Button(label="Previous")
        self.next_button = Gtk.Button(label="Next")
        self.present_button = Gtk.Button(label="Present")
        self.previous_button.connect("clicked", self._on_previous_interval)
        self.next_button.connect("clicked", self._on_next_interval)
        self.present_button.connect("clicked", self._on_present)
        for button in (self.previous_button, self.next_button, self.present_button):
            controls.pack_start(button, False, False, 0)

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

        self.interval_label = self._label(style="history-subtitle")
        root.pack_start(self.interval_label, False, False, 0)
        chart_frame = Gtk.Frame(label="Chronological factual Kp (UTC)")
        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(-1, 280)
        self.chart.set_hexpand(True)
        self.chart.connect("draw", self._draw_history_chart)
        chart_frame.add(self.chart)
        root.pack_start(chart_frame, False, True, 0)

        legend = self._label(
            "Markers: filled circle = accepted observation · "
            "diamond = authority revision · hollow = minute-only. "
            "Markers shrink with density. G lines mark NOAA third-step class entry.\n"
            "Disconnected traces indicate missing accepted three-hour periods.",
            style="history-subtitle",
        )
        root.pack_start(legend, False, False, 0)

        self.store = Gtk.ListStore(str, str, str, str, str, str, int)
        _configure_history_sort(self.store, self.result.records)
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
            column.set_sort_column_id(model_column)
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

        self._sync_interval_controls()

    def _sync_interval_controls(self) -> None:
        state = self.visualization_state
        indices = visible_journal_indices(state)
        self.store.clear()
        for index in indices:
            record = self.result.records[index]
            self.store.append((
                record.observation_time_utc.isoformat(),
                _disposition_text(record), f"{record.kp:.2f}",
                str(record.kp_class), record.g_label, _source_text(record), index,
            ))
        if indices:
            first = Gtk.TreePath.new_from_indices([0])
            self.tree.get_selection().select_path(first)
            self.tree.scroll_to_cell(first, None, False, 0.0, 0.0)
        else:
            self.details.set_text(state.empty_message)
        start, end = state.viewport_start_utc, state.viewport_end_utc
        interval = ("No interval" if start is None or end is None else
                    f"{start:%Y-%m-%d %H:%M} — {end:%Y-%m-%d %H:%M} UTC")
        self.interval_label.set_text(
            f"{interval} · {len(indices)} of {len(self.result.records)} records"
        )
        named = self.selected_preset != ALL_HISTORY_VIEW
        earliest = self._earliest_observation_time()
        self.previous_button.set_sensitive(
            named and start is not None and earliest is not None and start > earliest
        )
        self.next_button.set_sensitive(named and self.pages_back > 0)
        self.present_button.set_sensitive(named)

    def _on_previous_interval(self, _button) -> None:
        if self.previous_button.get_sensitive():
            self.pages_back += 1
            self._navigate()

    def _on_next_interval(self, _button) -> None:
        if self.next_button.get_sensitive():
            self.pages_back -= 1
            self._navigate()

    def _on_present(self, _button) -> None:
        if self.selected_preset != ALL_HISTORY_VIEW:
            self.pages_back = 0
            self.navigation_anchor_utc = self._current_time_utc()
            self._navigate()

    def _navigate(self) -> None:
        self.viewport_end_utc = navigation_end(
            self.navigation_anchor_utc, self.selected_preset, self.pages_back
        )
        self._refresh_visualization()

    @staticmethod
    def _current_time_utc() -> datetime:
        """Return the present UTC endpoint for a short-term viewport."""
        return datetime.now(timezone.utc)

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
        if preset in SHORT_TERM_HISTORY_PRESETS:
            return True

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
            self._sync_interval_controls()
            self.chart.queue_draw()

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

        self.pages_back = 0
        self.navigation_anchor_utc = self._current_time_utc()
        self.viewport_end_utc = self.navigation_anchor_utc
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
        scale: float = 1.0,
    ) -> None:
        left, top, right, bottom = _marker_bounds(point.marker_shape, x, y, scale)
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
        context.set_line_width(max(0.35, scale))
        context.stroke()

    def _draw_history_chart(self, widget, context) -> bool:
        state: HistoryVisualizationState = self.visualization_state
        allocation = widget.get_allocation()
        width = float(allocation.width)
        height = float(allocation.height)

        self._set_draw_color(context, self.appearance.card_background)
        context.rectangle(0.0, 0.0, width, height)
        context.fill()

        if state.viewport_start_utc is None or state.viewport_end_utc is None:
            self._set_draw_color(context, self.appearance.secondary_foreground)
            context.move_to(24.0, height / 2.0)
            context.show_text(state.empty_message)
            return False

        left = 38.0
        right = 40.0
        top = 18.0
        bottom = 45.0
        plot_width = max(1.0, width - left - right)
        plot_height = max(1.0, height - top - bottom)

        self._set_draw_color(context, self.appearance.border)
        context.set_line_width(1.0)
        context.rectangle(left, top, plot_width, plot_height)
        context.stroke()

        self._set_draw_color(context, self.appearance.secondary_foreground)
        context.select_font_face("Sans", 0, 0)
        context.set_font_size(11.0)
        normal_scale = state.kp_scale_min == 0.0 and state.kp_scale_max == 9.0
        if normal_scale:
            for kp in range(10):
                y = top + (1.0 - kp / 9.0) * plot_height
                self._set_draw_color(context, self.appearance.border)
                context.set_line_width(0.6)
                context.move_to(left, y)
                context.line_to(left + plot_width, y)
                context.stroke()
                self._set_draw_color(context, self.appearance.secondary_foreground)
                context.move_to(18.0, y + 4.0)
                context.show_text(str(kp))
            for level in range(1, 6):
                kp = level + 3.67
                y = top + (1.0 - kp / 9.0) * plot_height
                self._set_draw_color(context, self.appearance.secondary_foreground)
                context.set_line_width(0.5)
                context.set_dash([3.0, 4.0])
                context.move_to(left, y)
                context.line_to(left + plot_width, y)
                context.stroke()
                context.set_dash([])
                context.move_to(left + plot_width + 4.0, y + 4.0)
                context.show_text(f"G{level}")
        else:
            context.move_to(left, top - 4.0)
            context.show_text(f"Expanded scale: {state.kp_scale_min:g} to {state.kp_scale_max:g}")
        for fraction, label in history_axis_ticks(
            state.viewport_start_utc, state.viewport_end_utc, plot_width
        ):
            x = left + fraction * plot_width
            self._set_draw_color(context, self.appearance.border)
            context.move_to(x, top)
            context.line_to(x, top + plot_height)
            context.stroke()
            self._set_draw_color(context, self.appearance.secondary_foreground)
            extent = context.text_extents(label)
            if left + extent.width / 2 <= x <= left + plot_width - extent.width / 2:
                context.move_to(x - extent.width / 2, height - 25.0)
                context.show_text(label)
        self._set_draw_color(context, self.appearance.secondary_foreground)
        start_text = state.viewport_start_utc.strftime("%Y-%m-%d %H:%M")
        end_text = state.viewport_end_utc.strftime("%Y-%m-%d %H:%M")
        context.move_to(left, height - 8.0)
        context.show_text(start_text)
        context.move_to(left + plot_width - context.text_extents(end_text).width, height - 8.0)
        context.show_text(end_text)
        if state.is_empty:
            context.move_to(left + 10.0, top + plot_height / 2.0)
            context.show_text(state.empty_message)
            return False

        context.save()
        context.rectangle(left, top, plot_width, plot_height)
        context.clip()
        self._set_draw_color(context, self.appearance.focus_accent)
        context.set_line_width(1.0)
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

        scale = marker_scale(state, plot_width)
        for point in state.points:
            x, y = self._plot_position(
                point,
                left,
                top,
                plot_width,
                plot_height,
            )
            self._draw_marker(context, point, x, y, scale)
        context.restore()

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
            return f"{len(result.records)} record(s) · journal order preserved on disk"
        return (
            f"{len(result.records)} record(s) · journal order preserved on disk · ignored "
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
