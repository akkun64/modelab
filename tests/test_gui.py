"""GUI construction and self-test (skipped when no display is available)."""

import os
import subprocess
import sys
import unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")


def _tk_root():
    try:
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        return root
    except Exception:
        return None


class GuiTests(unittest.TestCase):
    def setUp(self):
        self.root = _tk_root()
        if self.root is None:
            self.skipTest("no display available for Tk")

    def tearDown(self):
        if getattr(self, "root", None) is not None:
            try:
                self.root.destroy()
            except Exception:
                pass

    def test_construction_validation_and_preview_updates(self):
        from modelab import gui, timings
        app = gui.ModeLabApp(self.root)
        self.assertIn(app.standard_var.get(),
                      ("cvt-rb2", "cvt-rb", "cvt"))
        self.root.update_idletasks()
        self.assertTrue(app.displays)
        self.assertTrue(app.display_var.get())
        self.assertTrue(app.preview_text.get("1.0", "end").strip())

        # Invalid numeric input shows an explanation, not an exception.
        app.standard_var.set("cvt-rb2")
        app.width_var.set("abc")
        app.generate_preview()
        text = app.preview_text.get("1.0", "end")
        self.assertIn("must be numbers", text)
        self.assertIn("invalid input", app.method_hint_var.get())
        with self.assertRaises(ValueError):
            app.read_inputs()

        app.width_var.set("2560")
        app.height_var.set("1440")
        app.refresh_var.set("120")
        app.standard_var.set("cvt-rb2")
        app._on_standard_change()
        self.root.update_idletasks()
        text = app.preview_text.get("1.0", "end")
        self.assertIn("2560x1440_120", text)
        self.assertNotIn("must be numbers", text)
        self.assertTrue(app.method_hint_var.get().startswith("Method:"))

        # Manual modelines: bad input is reported, valid input drives the
        # manual timing path.
        app.standard_var.set("manual")
        app._on_standard_change()
        self.assertTrue(app.modeline_var.get().strip())
        app.modeline_var.set("not a modeline")
        app.generate_preview()
        self.assertIn("modeline", app.preview_text.get("1.0", "end").lower())
        with self.assertRaises(ValueError):
            app.current_modeline()
        ml = timings.calc(1920, 1080, 60, "cvt-rb2")
        app.modeline_var.set(ml.timing_string())
        app.generate_preview()
        self.assertIn("(manual modeline)",
                      app.preview_text.get("1.0", "end"))

        # Negative input is rejected.
        app.standard_var.set("cvt")
        app.width_var.set("-5")
        with self.assertRaises(ValueError):
            app.read_inputs()
        self.root.update_idletasks()

    def test_default_standard_prefers_a_native_route(self):
        from modelab import gui
        from modelab.envdetect import Environment, Gpu

        kwin = Environment(session_type="wayland", compositor="kwin",
                           compositor_version=(6, 8, 4))
        self.assertEqual(gui.default_standard(kwin), "cvt-rb")
        old_kwin = Environment(session_type="wayland", compositor="kwin",
                               compositor_version=(6, 5, 0))
        self.assertEqual(gui.default_standard(old_kwin), "cvt-rb2")
        sway = Environment(session_type="wayland", compositor="sway")
        self.assertEqual(gui.default_standard(sway), "cvt-rb2")
        mutter = Environment(session_type="wayland", compositor="mutter")
        self.assertEqual(gui.default_standard(mutter), "cvt-rb2")
        labwc = Environment(session_type="wayland", compositor="labwc")
        self.assertEqual(gui.default_standard(labwc), "cvt")
        x11 = Environment(session_type="x11", compositor="x11")
        self.assertEqual(gui.default_standard(x11), "cvt-rb2")

    def test_monitor_description_is_populated(self):
        from modelab import gui
        app = gui.ModeLabApp(self.root)
        app.describe_monitor()
        self.assertTrue(app.monitor_var.get())

    def test_self_test_subprocess(self):
        env = dict(os.environ)
        proc = subprocess.run(
            [sys.executable, "-m", "modelab", "--self-test"],
            cwd=os.path.abspath(ROOT), text=True, capture_output=True,
            timeout=60, env=env)
        self.assertEqual(proc.returncode, 0,
                         proc.stdout + "\n" + proc.stderr)
        self.assertIn("self-test passed", proc.stdout)


if __name__ == "__main__":
    unittest.main()
