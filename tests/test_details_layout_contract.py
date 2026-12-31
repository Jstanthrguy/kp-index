"""Headless guards for Details dialog layout; native allocation is checked separately."""
import ast
import unittest
from pathlib import Path


class DetailsLayoutContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (Path(__file__).resolve().parents[1] / "space_weather_monitor/app.py").read_text()
        cls.node = next(n for n in ast.parse(source).body
                        if isinstance(n, ast.ClassDef) and n.name == "DetailsDialog")
        cls.calls = [n for n in ast.walk(cls.node) if isinstance(n, ast.Call)]

    def test_single_expanding_scroll_container(self):
        scrollers = [n for n in self.calls if ast.unparse(n.func) == "Gtk.ScrolledWindow"]
        self.assertEqual(len(scrollers), 1)
        calls = {ast.unparse(n) for n in self.calls}
        self.assertIn("scroller.set_vexpand(True)", calls)
        self.assertIn("self.get_content_area().pack_start(scroller, True, True, 0)", calls)

    def test_message_is_selectable_wrapped_and_not_nested_scroller(self):
        calls = {ast.unparse(n) for n in self.calls}
        self.assertIn("message.set_selectable(True)", calls)
        self.assertIn("message.set_line_wrap(True)", calls)
        self.assertIn("message.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)", calls)
        self.assertIn("message_frame.add(message)", calls)
        self.assertIn("message.set_text(snapshot.alerts[0].message)", calls)

    def test_dialog_initial_size_uses_content_and_monitor_workarea(self):
        calls = {ast.unparse(n) for n in self.calls}
        self.assertIn("monitor.get_workarea()", calls)
        self.assertIn("outer.get_preferred_height_for_width(max(1, width - 32))", calls)
        self.assertIn("self.set_default_size(width, min(height_limit, max(260, natural_height + 64)))", calls)
