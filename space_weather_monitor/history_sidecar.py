from __future__ import annotations

import argparse
import sys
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


class HistorySidecarWindow(Gtk.ApplicationWindow):
    """Read-only journal-order presentation of accepted historical facts."""

    def __init__(
        self,
        application: Gtk.Application,
        history_path: Path | None = None,
    ) -> None:
        super().__init__(application=application, title="Kp History")
        self.history_path = history_path
        self.result = read_history(history_path)
        self.appearance = build_appearance_state({})

        self.set_default_size(920, 620)
        self.set_size_request(640, 420)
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
