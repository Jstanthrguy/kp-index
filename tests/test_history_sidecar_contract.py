from __future__ import annotations

import ast
import hashlib
import unittest
from pathlib import Path
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[1]
READER_PATH = ROOT / "space_weather_monitor" / "history_reader.py"
VISUALIZATION_PATH = ROOT / "space_weather_monitor" / "history_visualization.py"
SIDECAR_PATH = ROOT / "space_weather_monitor" / "history_sidecar.py"
APP_PATH = ROOT / "space_weather_monitor" / "app.py"
MAIN_PATH = ROOT / "space_weather_monitor" / "main.py"
PACKAGE_ENTRY_PATH = ROOT / "space_weather_monitor" / "__main__.py"
WRITER_PATH = ROOT / "space_weather_monitor" / "history.py"


def imported_modules(tree: ast.AST) -> set[str]:
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def referenced_identifiers(tree: ast.AST) -> set[str]:
    identifiers: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            identifiers.add(node.id)
        elif isinstance(node, ast.Attribute):
            identifiers.add(node.attr)
    return identifiers


def call_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            names.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            names.add(node.func.attr)
    return names


class HistorySidecarContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.reader_source = READER_PATH.read_text(encoding="utf-8")
        cls.visualization_source = VISUALIZATION_PATH.read_text(encoding="utf-8")
        cls.sidecar_source = SIDECAR_PATH.read_text(encoding="utf-8")
        cls.reader_tree = ast.parse(cls.reader_source)
        cls.visualization_tree = ast.parse(cls.visualization_source)
        cls.sidecar_tree = ast.parse(cls.sidecar_source)

    def test_visualization_imports_no_graphics_toolkit(self) -> None:
        imports = imported_modules(self.visualization_tree)
        forbidden_modules = {
            "gi",
            "gi.repository",
            "Gtk",
            "Gdk",
            "Cairo",
            "cairo",
        }
        self.assertTrue(forbidden_modules.isdisjoint(imports), imports)
        forbidden_identifiers = {"gi", "Gtk", "Gdk", "Cairo", "cairo"}
        self.assertTrue(
            forbidden_identifiers.isdisjoint(
                referenced_identifiers(self.visualization_tree)
            )
        )

    def test_visualization_has_no_filesystem_or_network_authority(self) -> None:
        imports = imported_modules(self.visualization_tree)
        forbidden_modules = {
            "os",
            "pathlib",
            "socket",
            "urllib",
            "urllib.request",
            "requests",
            "httpx",
            "aiohttp",
            "noaa_client",
            "space_weather_monitor.noaa_client",
        }
        self.assertTrue(forbidden_modules.isdisjoint(imports), imports)
        forbidden_calls = {
            "open",
            "write",
            "writelines",
            "write_text",
            "write_bytes",
            "mkdir",
            "replace",
            "rename",
            "unlink",
            "truncate",
            "urlopen",
            "fetch_snapshot",
        }
        calls = call_names(self.visualization_tree)
        self.assertTrue(forbidden_calls.isdisjoint(calls), calls)

    def test_visualization_references_no_operational_or_writer_authority(self) -> None:
        identifiers = referenced_identifiers(self.visualization_tree)
        forbidden_identifiers = {
            "NoaaClient",
            "AlertEngine",
            "Notifier",
            "SpaceWeatherSnapshot",
            "KpObservation",
            "append_snapshot",
        }
        self.assertTrue(forbidden_identifiers.isdisjoint(identifiers))
        imports = imported_modules(self.visualization_tree)
        forbidden_modules = {
            "history",
            "space_weather_monitor.history",
            "alert_engine",
            "space_weather_monitor.alert_engine",
            "notifiers",
            "space_weather_monitor.notifiers",
            "models",
            "space_weather_monitor.models",
        }
        self.assertTrue(forbidden_modules.isdisjoint(imports), imports)

    def test_visualization_contains_no_timers_threads_or_implicit_clock(self) -> None:
        imports = imported_modules(self.visualization_tree)
        self.assertTrue({"threading", "time"}.isdisjoint(imports), imports)
        forbidden_calls = {
            "Thread",
            "Timer",
            "timeout_add",
            "timeout_add_seconds",
            "idle_add",
            "now",
            "utcnow",
        }
        calls = call_names(self.visualization_tree)
        self.assertTrue(forbidden_calls.isdisjoint(calls), calls)

    def test_standalone_gtk_application_and_module_entrypoint_exist(self) -> None:
        classes = {
            node.name: ast.unparse(node.bases[0])
            for node in self.sidecar_tree.body
            if isinstance(node, ast.ClassDef) and node.bases
        }
        self.assertEqual("Gtk.Application", classes["HistorySidecarApplication"])
        self.assertEqual("Gtk.ApplicationWindow", classes["HistorySidecarWindow"])
        self.assertIn('if __name__ == "__main__":', self.sidecar_source)
        self.assertIn("raise SystemExit(main())", self.sidecar_source)

    def test_sidecar_has_drawing_area_resolved_state_seam(self) -> None:
        self.assertIn("Gtk.DrawingArea()", self.sidecar_source)
        self.assertIn("build_history_visualization", self.sidecar_source)
        self.assertIn("self.visualization_state", self.sidecar_source)
        self.assertIn('connect("draw", self._draw_history_chart)', self.sidecar_source)

    def test_circle_marker_starts_fresh_cairo_path_before_arc(self) -> None:
        from types import SimpleNamespace

        from space_weather_monitor.history_sidecar import HistorySidecarWindow
        from space_weather_monitor.history_visualization import (
            MARKER_CIRCLE,
            MARKER_SOLID,
        )

        calls: list[str] = []

        class FakeContext:
            def new_path(self) -> None:
                calls.append("new_path")

            def arc(self, *_args) -> None:
                calls.append("arc")

            def fill_preserve(self) -> None:
                calls.append("fill_preserve")

            def set_line_width(self, _width: float) -> None:
                calls.append("set_line_width")

            def stroke(self) -> None:
                calls.append("stroke")

        class FakeWindow:
            appearance = SimpleNamespace(
                focus_accent="#ffffff",
                card_background="#000000",
                foreground="#ffffff",
            )

            @staticmethod
            def _set_draw_color(_context, _color: str) -> None:
                calls.append("set_color")

        point = SimpleNamespace(
            marker_shape=MARKER_CIRCLE,
            marker_fill=MARKER_SOLID,
        )

        HistorySidecarWindow._draw_marker(
            FakeWindow(),
            FakeContext(),
            point,
            100.0,
            100.0,
        )

        self.assertIn("new_path", calls)
        self.assertIn("arc", calls)
        self.assertLess(calls.index("new_path"), calls.index("arc"))

    def test_same_center_circle_extends_beyond_revision_diamond(self) -> None:
        from space_weather_monitor.history_sidecar import _marker_bounds
        from space_weather_monitor.history_visualization import (
            MARKER_CIRCLE,
            MARKER_DIAMOND,
        )

        center = (37.0, 41.0)
        circle = _marker_bounds(MARKER_CIRCLE, *center)
        diamond = _marker_bounds(MARKER_DIAMOND, *center)

        circle_center = (
            (circle[0] + circle[2]) / 2.0,
            (circle[1] + circle[3]) / 2.0,
        )
        diamond_center = (
            (diamond[0] + diamond[2]) / 2.0,
            (diamond[1] + diamond[3]) / 2.0,
        )
        self.assertEqual(center, circle_center)
        self.assertEqual(center, diamond_center)
        self.assertGreater(circle[2] - circle[0], diamond[2] - diamond[0])
        self.assertGreater(circle[3] - circle[1], diamond[3] - diamond[1])

    def test_sidecar_retains_journal_table_and_provenance_details(self) -> None:
        identifiers = referenced_identifiers(self.sidecar_tree)
        self.assertIn("ListStore", identifiers)
        self.assertIn("TreeView", identifiers)
        self.assertIn("_on_selection_changed", identifiers)
        self.assertIn("Provenance:", self.sidecar_source)
        self.assertIn("Source URL:", self.sidecar_source)
        self.assertIn("journal order", self.sidecar_source)

    def test_sidecar_imports_no_operational_application_authority(self) -> None:
        imports = imported_modules(self.sidecar_tree)
        forbidden = {
            "app",
            "space_weather_monitor.app",
            "main",
            "space_weather_monitor.main",
            "landing_page",
            "space_weather_monitor.landing_page",
            "landing_page_view",
            "space_weather_monitor.landing_page_view",
            "presentation",
            "space_weather_monitor.presentation",
        }
        self.assertTrue(forbidden.isdisjoint(imports), imports & forbidden)
        identifiers = referenced_identifiers(self.sidecar_tree)
        self.assertNotIn("MonitorWindow", identifiers)
        self.assertNotIn("SpaceWeatherApplication", identifiers)

    def test_sidecar_and_reader_import_no_network_or_noaa_authority(self) -> None:
        forbidden_modules = {
            "noaa_client",
            "space_weather_monitor.noaa_client",
            "urllib.request",
            "requests",
            "httpx",
            "aiohttp",
            "socket",
            "diagnostics",
            "space_weather_monitor.diagnostics",
        }
        for tree in (self.sidecar_tree, self.reader_tree):
            imports = imported_modules(tree)
            self.assertTrue(
                forbidden_modules.isdisjoint(imports),
                imports & forbidden_modules,
            )

    def test_sidecar_and_reader_reference_no_alert_or_output_authority(self) -> None:
        forbidden_identifiers = {
            "NoaaClient",
            "AlertEngine",
            "Notifier",
            "SpaceWeatherSnapshot",
            "KpObservation",
        }
        forbidden_modules = {
            "alert_engine",
            "space_weather_monitor.alert_engine",
            "notifiers",
            "space_weather_monitor.notifiers",
        }
        for tree in (self.sidecar_tree, self.reader_tree):
            self.assertTrue(
                forbidden_identifiers.isdisjoint(referenced_identifiers(tree))
            )
            self.assertTrue(
                forbidden_modules.isdisjoint(imported_modules(tree))
            )

    def test_reader_does_not_import_writer_or_private_decoders(self) -> None:
        imports = imported_modules(self.reader_tree)
        self.assertNotIn("history", imports)
        self.assertNotIn("space_weather_monitor.history", imports)
        self.assertNotIn("_decode_complete_record", self.reader_source)

    def test_reader_and_sidecar_contain_no_journal_write_or_repair_calls(self) -> None:
        forbidden_calls = {
            "open",
            "write",
            "writelines",
            "write_text",
            "write_bytes",
            "mkdir",
            "replace",
            "rename",
            "unlink",
            "truncate",
            "append_snapshot",
        }
        for name, tree in (
            ("reader", self.reader_tree),
            ("sidecar", self.sidecar_tree),
        ):
            calls = call_names(tree)
            self.assertTrue(
                forbidden_calls.isdisjoint(calls),
                f"{name}: {calls & forbidden_calls}",
            )
        self.assertIn("read_bytes", call_names(self.reader_tree))

    def test_period_wording_uses_stored_source_kind_not_null_period(self) -> None:
        from space_weather_monitor.history_sidecar import _period_text

        minute_only = SimpleNamespace(
            source_kind="minute_only",
            period_hours=None,
        )
        unavailable_period = SimpleNamespace(
            source_kind="three_hour_current_observed",
            period_hours=None,
        )

        self.assertEqual("provisional minute-only", _period_text(minute_only))
        neutral_text = _period_text(unavailable_period)
        self.assertEqual("period unavailable", neutral_text)
        self.assertNotIn("minute", neutral_text.lower())
        self.assertNotIn("provisional", neutral_text.lower())

    def test_sidecar_contains_no_noaa_timers_or_polling_loops(self) -> None:
        imports = imported_modules(self.sidecar_tree)
        self.assertNotIn("threading", imports)
        forbidden_calls = {
            "timeout_add",
            "timeout_add_seconds",
            "idle_add",
            "fetch_snapshot",
            "select_operational_kp",
        }
        calls = call_names(self.sidecar_tree)
        self.assertTrue(forbidden_calls.isdisjoint(calls), calls & forbidden_calls)
        self.assertNotIn("while", {type(node).__name__.lower() for node in ast.walk(self.sidecar_tree)})

    def test_sidecar_accepts_an_explicit_isolated_history_path(self) -> None:
        application = next(
            node
            for node in self.sidecar_tree.body
            if isinstance(node, ast.ClassDef)
            and node.name == "HistorySidecarApplication"
        )
        initializer = next(
            node
            for node in application.body
            if isinstance(node, ast.FunctionDef) and node.name == "__init__"
        )
        argument_names = {argument.arg for argument in initializer.args.args}
        self.assertIn("history_path", argument_names)
        self.assertIn('"--history"', self.sidecar_source)
        self.assertIn("read_history(history_path)", self.sidecar_source)

    def test_sidecar_uses_pure_default_appearance_without_loading_config(self) -> None:
        self.assertIn("build_appearance_state({})", self.sidecar_source)
        self.assertNotIn("load_config", referenced_identifiers(self.sidecar_tree))

    def test_temporal_viewport_preset_contract_is_exact(self) -> None:
        from space_weather_monitor.history_visualization import (
            DEFAULT_HISTORY_PRESET,
            HISTORY_PRESETS,
        )

        self.assertEqual(
            (
                "6h",
                "12h",
                "24h",
                "48h",
                "72h",
                "7d",
                "14d",
                "27d",
                "30d",
                "90d",
                "6m",
                "1y",
                "3y",
                "5y",
                "10y",
            ),
            HISTORY_PRESETS,
        )
        self.assertEqual("48h", DEFAULT_HISTORY_PRESET)

    def test_sidecar_contains_present_anchored_fit_to_width_controls(self) -> None:
        self.assertIn("Gtk.DrawingArea()", self.sidecar_source)
        self.assertIn("Gtk.ListStore(str, bool)", self.sidecar_source)
        self.assertIn("Gtk.ComboBox.new_with_model", self.sidecar_source)
        self.assertIn('"sensitive"', self.sidecar_source)
        self.assertIn("_on_preset_changed", self.sidecar_source)
        self.assertIn("queue_draw", self.sidecar_source)
        self.assertIn(
            "self.viewport_end_utc = self._current_time_utc()",
            self.sidecar_source,
        )
        self.assertIn(
            "self.navigation_anchor_utc = self._current_time_utc()",
            self.sidecar_source,
        )
        self.assertIn(
            "if preset in SHORT_TERM_HISTORY_PRESETS:",
            self.sidecar_source,
        )
        self.assertNotIn("Gtk.Adjustment.new", self.sidecar_source)
        self.assertNotIn("Gtk.Scrollbar.new", self.sidecar_source)
        for control in ("Previous", "Next", "Present"):
            self.assertIn(f'Gtk.Button(label="{control}")', self.sidecar_source)
        self.assertIn("visible_journal_indices(state)", self.sidecar_source)
        self.assertIn("navigation_end(", self.sidecar_source)

    def test_sidecar_present_anchor_uses_clock_without_polling_authority(self) -> None:
        calls = call_names(self.sidecar_tree)
        self.assertIn("now", calls)
        self.assertNotIn("utcnow", calls)
        self.assertNotIn("timeout_add", calls)
        self.assertNotIn("timeout_add_seconds", calls)
        self.assertNotIn("fetch_snapshot", calls)

    def test_all_view_and_available_history_are_explicit(self) -> None:
        from datetime import datetime, timezone

        from space_weather_monitor.history_sidecar import (
            _format_available_history_span,
        )
        from space_weather_monitor.history_visualization import (
            ALL_HISTORY_VIEW,
            HISTORY_PRESETS,
            HISTORY_VIEW_OPTIONS,
        )

        self.assertEqual("All", ALL_HISTORY_VIEW)
        self.assertEqual(
            HISTORY_PRESETS + ("All",),
            HISTORY_VIEW_OPTIONS,
        )

        start = datetime(
            2026,
            8,
            20,
            15,
            tzinfo=timezone.utc,
        )
        end = datetime(
            2026,
            8,
            30,
            3,
            tzinfo=timezone.utc,
        )

        self.assertEqual(
            "Available history: 9d 12h",
            _format_available_history_span(start, end),
        )
        self.assertIn(
            "Available history:",
            self.sidecar_source,
        )

    def test_history_table_sort_is_newest_first_and_typed(self) -> None:
        from datetime import datetime, timedelta, timezone
        from space_weather_monitor.history_sidecar import Gtk, _configure_history_sort

        start = datetime(2026, 11, 1, tzinfo=timezone.utc)
        records = (
            SimpleNamespace(observation_time_utc=start, kp=9.0, kp_class=9,
                            g_level=5, record_disposition="AUTHORITY_REVISION",
                            source_kind="three_hour_observed"),
            SimpleNamespace(observation_time_utc=start + timedelta(hours=3),
                            kp=2.0, kp_class=2, g_level=0,
                            record_disposition="NEW_EFFECTIVE_OBSERVATION",
                            source_kind="three_hour_current_estimated"),
            SimpleNamespace(observation_time_utc=start + timedelta(hours=3),
                            kp=10.0, kp_class=9, g_level=5,
                            record_disposition="AUTHORITY_REVISION",
                            source_kind="three_hour_observed"),
        )
        store = Gtk.ListStore(str, str, str, str, str, str, int)
        _configure_history_sort(store, records)
        def populate():
            for index, record in enumerate(records):
                store.append((record.observation_time_utc.isoformat(), "",
                              str(record.kp), str(record.kp_class), "", "", index))
        def indices():
            return [row[6] for row in store]

        populate()
        self.assertEqual([2, 1, 0], indices())
        store.set_sort_column_id(0, Gtk.SortType.ASCENDING)
        self.assertEqual([0, 1, 2], indices())
        store.set_sort_column_id(2, Gtk.SortType.ASCENDING)
        self.assertEqual([1, 0, 2], indices())
        store.set_sort_column_id(2, Gtk.SortType.DESCENDING)
        self.assertEqual([2, 0, 1], indices())
        store.clear()
        populate()
        self.assertEqual([2, 0, 1], indices())
        store.set_sort_column_id(4, Gtk.SortType.ASCENDING)
        self.assertEqual([1, 0, 2], indices())
        self.assertEqual([9.0, 2.0, 10.0], [record.kp for record in records])
        self.assertIn("column.set_sort_column_id(model_column)", self.sidecar_source)

    def test_sidecar_table_remains_independently_scrollable_and_journal_order(self) -> None:
        self.assertIn("Gtk.ScrolledWindow()", self.sidecar_source)
        self.assertIn("self.tree = Gtk.TreeView", self.sidecar_source)
        self.assertIn("journal order", self.sidecar_source)

    def test_operational_entrypoints_and_writer_have_approved_fingerprints(self) -> None:
        # Historical history-sidecar app.py freeze: a9b55814b98521517f9af28716fbbd4af806f235
        # Original app.py SHA256: 078dd13d98a77e4043bc9bbb2a68fcb6d4542405e58424236ba76b7352239439
        # I2 changes only accepted notification lifecycle wiring in app.py;
        # main entrypoints and the history writer retain their frozen hashes.
        # KPA-05B2 supersedes the app.py fingerprint for the qualified GTK
        # output-coordinator integration; activation remains gated.
        # KPA-07B supersedes app.py and main.py for runtime bootstrap and shutdown.
        # KPH-08A accepts only the bounded startup panel-readiness correction in app.py.
        # Details layout candidate: only dialog layout and Pango import differ.
        expected = {
            APP_PATH: "776852eb399f23e09cf3a3ae02d141c06177271f4a39aa55b06a61c32e743594",
            MAIN_PATH: "5c4da26e38702da2b83cbfee3b13af034d3e727f585540de43174fcd280176c2",
            PACKAGE_ENTRY_PATH: "130acafaef8483625c857235eb995dace14121a5ba10eec2c7464c9f045153a7",
            WRITER_PATH: "9f56834abf2288a7bfe0e7192598caa508ad2cab7f43e07a90b0f84b0487d816",
        }
        for path, digest in expected.items():
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest(), path)

    def test_i1_reader_is_byte_identical(self) -> None:
        expected = "98884201067886544861576bc2efe81f90edd600abbc14c286d64d7d38d968d0"
        self.assertEqual(
            expected,
            hashlib.sha256(READER_PATH.read_bytes()).hexdigest(),
        )


if __name__ == "__main__":
    unittest.main()
