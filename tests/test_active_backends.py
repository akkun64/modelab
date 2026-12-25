"""Tests for active-timing parsing and compositor helpers."""

import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import active, backends, hostenv, stretch, timings
from modelab.backends import _Completed
from modelab.envdetect import Connector, Environment, Gpu

STATE = """\
crtc[73]: crtc-0
\tactive=1
\tmode: "1920x1080": 60 138500 1920 1968 2000 2080 1080 1083 1088 1111 0x48 0x1
\tprops:
\t\tACTIVE: 1
crtc[74]: crtc-1
\tactive=0
\tmode: "1024x768": 60 65000 1024 1048 1184 1344 768 771 777 806 0x40 0x0
connector[96]: DP-1
\tconnector_id=96
\tcrtc=crtc-0
\tmodes: "1920x1080": 60 138500 1920 1968 2000 2080 1080 1083 1088 1111 0x48 0x5
connector[97]: HDMI-A-1
\tcrtc=crtc-1
connector[98]: eDP-1
\tcrtc=(null)
connector[99]: DP-2
\tcrtc=crtc-9
"""

INTERLACED_STATE = """\
crtc[1]: crtc-0
\tactive=1
\tmode: "1920x1080i": 60 74250 1920 2008 2052 2200 1080 1084 1089 1125 0x40 0x15
connector[2]: HDMI-A-1
\tcrtc=crtc-0
"""


class ActiveStateTests(unittest.TestCase):
    def test_parse_state_maps_active_connectors_only(self):
        parsed = active.parse_state(STATE)
        self.assertEqual(list(parsed), ["DP-1"])
        ml, interlaced = parsed["DP-1"]
        self.assertFalse(interlaced)
        self.assertEqual(ml.clock_khz, 138500)
        self.assertEqual((ml.hdisplay, ml.htotal, ml.vtotal), (1920, 2080, 1111))
        self.assertTrue(ml.hsync_positive)
        self.assertFalse(ml.vsync_positive)

    def test_identify_standard(self):
        parsed = active.parse_state(STATE)
        ml, _ = parsed["DP-1"]
        self.assertEqual(active.identify_standard(ml), "cvt-rb")
        custom = timings.parse_modeline(
            "123.456 1920 1930 1961 2000 1080 1081 1082 1111 +hsync +vsync")
        self.assertIsNone(active.identify_standard(custom))

    def test_interlaced_flag(self):
        parsed = active.parse_state(INTERLACED_STATE)
        ml, interlaced = parsed["HDMI-A-1"]
        self.assertTrue(interlaced)
        self.assertEqual(ml.vtotal, 1125)

    def test_read_all_walks_debugfs_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            for minor, text in (("1", STATE), ("2", INTERLACED_STATE)):
                d = os.path.join(td, minor)
                os.makedirs(d)
                with open(os.path.join(d, "state"), "w") as f:
                    f.write(text)
            rows = active.read_all(td)
            by_conn = {(minor, conn): (ml, il) for minor, conn, ml, il in rows}
            self.assertIn(("1", "DP-1"), by_conn)
            self.assertIn(("2", "HDMI-A-1"), by_conn)
            self.assertTrue(by_conn[("2", "HDMI-A-1")][1])

    def test_read_all_errors(self):
        with tempfile.TemporaryDirectory() as td:
            # Existing but no state files: empty list, not an error.
            self.assertEqual(active.read_all(td), [])
        with self.assertRaises(PermissionError):
            active.read_all("/nonexistent-dri-dir-xyz")

    def test_report_with_fake_state_and_missing(self):
        with tempfile.TemporaryDirectory() as td:
            d = os.path.join(td, "1")
            os.makedirs(d)
            with open(os.path.join(d, "state"), "w") as f:
                f.write(STATE)
            text = active.report(td)
            self.assertIn("DP-1 (dri/1): 1920x1080 @ 59.9339 Hz", text)
            self.assertIn("138.500 MHz", text)
            self.assertIn("Modeline 138.50", text)
            self.assertIn("CVT-RB", text)
        text = active.report("/nonexistent-dri-dir-xyz")
        self.assertIn("needs root", text)
        with tempfile.TemporaryDirectory() as td:
            self.assertIn("No active outputs", active.report(td))


def make_env(**kw):
    base = dict(session_type="wayland", compositor="kwin",
                compositor_version=(6, 8, 0),
                gpus=[Gpu("card1", "amdgpu")],
                connectors=[Connector("card1", "eDP-1", "connected",
                                      enabled="enabled", has_edid=True,
                                      modes=("1920x1080",))])
    base.update(kw)
    return Environment(**base)


class FakeRun:
    """Patch backends.run with a function and record calls."""

    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, cmd, timeout=15.0):
        self.calls.append(list(cmd))
        resp = self.responses(cmd) if callable(self.responses) \
            else self.responses.get(tuple(cmd), self.responses.get(cmd[0]))
        if resp is None:
            return _Completed(127, "", f"{cmd[0]}: command not found")
        if isinstance(resp, str):
            return _Completed(0, resp, "")
        return resp


class KernelTests(unittest.TestCase):
    def test_kernel_has_mode(self):
        with tempfile.TemporaryDirectory() as td:
            d = os.path.join(td, "card1-eDP-1")
            os.makedirs(d)
            with open(os.path.join(d, "modes"), "w") as f:
                f.write("1920x1080\n2560x1440\n")
            self.assertTrue(backends.kernel_has_mode("card1", "eDP-1",
                                                     2560, 1440, sysfs=td))
            self.assertFalse(backends.kernel_has_mode("card1", "eDP-1",
                                                      3840, 2160, sysfs=td))
            self.assertFalse(backends.kernel_has_mode("card1", "DP-1",
                                                      1920, 1080, sysfs=td))


class KWinHelperTests(unittest.TestCase):
    @staticmethod
    def state_json(current, modes):
        return json.dumps({"outputs": [{
            "name": "eDP-1", "currentModeId": current,
            "modes": [{"id": str(mid), "name": f"{w}x{h}@{r}",
                       "refreshRate": r, "size": {"width": w, "height": h}}
                      for mid, w, h, r in modes]},
            {"name": "DP-1", "currentModeId": "7",
             "modes": [{"id": "7", "refreshRate": 60.0,
                        "size": {"width": 1920, "height": 1080}}]}]})

    def test_kwin_state(self):
        data = self.state_json("1", [(1, 1920, 1080, 60.0),
                                     (2, 2560, 1440, 120.0)])
        fake = FakeRun({("kscreen-doctor", "-j"): data})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.kwin_state("eDP-1"), ("1", {"1", "2"}))
            self.assertIsNone(backends.kwin_state("HDMI-A-1"))
        with mock.patch.object(backends, "run", FakeRun({"kscreen-doctor": "not json"})):
            self.assertIsNone(backends.kwin_state("eDP-1"))

    def test_kwin_mode_for_rate(self):
        data = self.state_json("1", [(1, 1920, 1080, 60.0),
                                     (2, 2560, 1440, 120.0),
                                     (3, 2560, 1440, 119.88)])
        fake = FakeRun({"kscreen-doctor": data})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.kwin_mode_for_rate(
                "eDP-1", 2560, 1440, 120.0), "2")
            # Within the 0.75 Hz tolerance the nearest mode is chosen.
            self.assertEqual(backends.kwin_mode_for_rate(
                "eDP-1", 2560, 1440, 119.5), "3")
            # Far outside the tolerance nothing matches.
            self.assertIsNone(backends.kwin_mode_for_rate(
                "eDP-1", 2560, 1440, 100.0))
            self.assertIsNone(backends.kwin_mode_for_rate(
                "eDP-1", 2560, 1440, 144.0))
            self.assertIsNone(backends.kwin_mode_for_rate(
                "eDP-1", 3840, 2160, 60.0))

    def test_add_custom_mode(self):
        before = self.state_json("1", [(1, 1920, 1080, 60.0)])
        after = self.state_json("2", [(1, 1920, 1080, 60.0),
                                      (2, 2560, 1440, 120.0)])
        calls = iter([before, after])

        def responder(cmd):
            if cmd[0] == "kscreen-doctor" and cmd[1] == "-j":
                return next(calls)
            if "addCustomMode" in cmd[1]:
                return ""
            return None

        fake = FakeRun(responder)
        with mock.patch.object(backends, "run", fake):
            mode_id, err = backends.kwin_add_custom_mode(
                "eDP-1", 2560, 1440, 120.0, reduced=True)
        self.assertEqual((mode_id, err), ("2", ""))
        self.assertIn(["kscreen-doctor",
                       "output.eDP-1.addCustomMode.2560.1440.120000.reduced"],
                      fake.calls)

        # No new mode: report a useful error.
        before = self.state_json("1", [(1, 1920, 1080, 60.0)])
        states = iter([before, before])
        def no_new(cmd):
            return next(states) if cmd[1] == "-j" else ""
        with mock.patch.object(backends, "run", FakeRun(no_new)):
            mode_id, err = backends.kwin_add_custom_mode(
                "eDP-1", 2560, 1440, 120.0)
        self.assertIsNone(mode_id)
        self.assertIn("did not add a new mode", err)

        # Two new modes at once: refuse to guess.
        many = self.state_json("3", [(1, 1920, 1080, 60.0),
                                     (2, 2560, 1440, 120.0),
                                     (3, 2560, 1440, 121.0)])
        states = iter([before, many])
        def ambiguous(cmd):
            return next(states) if cmd[1] == "-j" else ""
        with mock.patch.object(backends, "run", FakeRun(ambiguous)):
            mode_id, err = backends.kwin_add_custom_mode(
                "eDP-1", 2560, 1440, 120.0)
        self.assertIsNone(mode_id)
        self.assertIn("more than one", err)

        # Failure to read the state.
        with mock.patch.object(backends, "run", FakeRun({})):
            self.assertEqual(backends.kwin_add_custom_mode("eDP-1", 1, 1, 60),
                             (None, "could not read the display configuration"))

    def test_remove_custom_mode_by_id_and_listing(self):
        fake = FakeRun({"kscreen-doctor": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertTrue(backends.kwin_remove_custom_mode(
                "eDP-1", 2560, 1440, mode_id="5"))
        self.assertEqual(fake.calls[0][1],
                         "output.eDP-1.removeCustomMode.5")

        ansi = "\x1b[01;32m"
        listing = (
            f"{ansi}Output: {ansi}1 DP-1 uuid\n"
            "\tCustom modes: None\n"
            f"{ansi}Output: {ansi}2 eDP-1 uuid\n"
            f"{ansi}\tCustom modes:{ansi} 5:2560x1440@120.00 6:1920x1080@75.00\n"
            "\tGeometry: 0,0\n"
            f"{ansi}Output: {ansi}3 HDMI-A-1 uuid\n"
            f"{ansi}\tCustom modes:{ansi} 9:2560x1440@60.00\n"
        )
        def responder(cmd):
            if cmd[1:] == ["-o"]:
                return listing
            if "removeCustomMode" in cmd[1]:
                return ""
            return None
        fake = FakeRun(responder)
        with mock.patch.object(backends, "run", fake):
            self.assertTrue(backends.kwin_remove_custom_mode("eDP-1",
                                                             2560, 1440))
            self.assertFalse(backends.kwin_remove_custom_mode("DP-1",
                                                              2560, 1440))
            self.assertTrue(backends.kwin_remove_custom_mode("HDMI-A-1",
                                                             2560, 1440))
        removes = [c for c in fake.calls if "removeCustomMode" in c[1]]
        self.assertEqual(removes, [
            ["kscreen-doctor", "output.eDP-1.removeCustomMode.5"],
            ["kscreen-doctor", "output.HDMI-A-1.removeCustomMode.9"]])

    def test_remove_handles_multiline_custom_modes(self):
        listing = ("Output: 1 eDP-1 uuid\n"
                   "\tCustom modes: 5:2560x1440@120.00\n"
                   "6:1920x1080@75.00\n"
                   "\tGeometry: 0,0\n")
        fake = FakeRun(lambda cmd: listing if cmd[1:] == ["-o"] else "")
        with mock.patch.object(backends, "run", fake):
            self.assertTrue(backends.kwin_remove_custom_mode("eDP-1",
                                                             2560, 1440))
        self.assertEqual(fake.calls[-1][1],
                         "output.eDP-1.removeCustomMode.5")


class OtherCompositorTests(unittest.TestCase):
    def test_set_mode_dispatch(self):
        env_x11 = make_env(session_type="x11", compositor="x11")
        fake = FakeRun({"xrandr": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.set_mode(env_x11, "eDP-1", 1920, 1080,
                                               59.94), (True, ""))
        self.assertEqual(fake.calls[0], ["xrandr", "--output", "eDP-1",
                                         "--mode", "1920x1080", "--rate",
                                         "59.94"])

        fake = FakeRun({"swaymsg": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.set_mode(make_env(compositor="sway"),
                                               "eDP-1", 1920, 1080, 60),
                             (True, ""))
        self.assertEqual(fake.calls[0],
                         ["swaymsg", "output eDP-1 mode 1920x1080@60Hz"])

        fake = FakeRun({"wlr-randr": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.set_mode(make_env(compositor="labwc"),
                                               "eDP-1", 1920, 1080, 60),
                             (True, ""))
        self.assertEqual(fake.calls[0],
                         ["wlr-randr", "--output", "eDP-1", "--mode",
                          "1920x1080@60Hz"])

        with mock.patch.object(backends, "run", FakeRun({})):
            ok, msg = backends.set_mode(make_env(compositor="mutter"),
                                        "eDP-1", 1920, 1080, 60)
        self.assertFalse(ok)
        self.assertIn("gdctl", msg)          # command not found message

    def test_gnome_refuses_multi_display(self):
        env = make_env(compositor="mutter", connectors=[
            Connector("card1", "eDP-1", "connected"),
            Connector("card1", "DP-1", "connected")])
        fake = FakeRun({})
        with mock.patch.object(backends, "run", fake):
            ok, msg = backends.gnome_set_mode(env, "eDP-1", 1920, 1080, 60)
        self.assertFalse(ok)
        self.assertIn("more than one display", msg)
        self.assertEqual(fake.calls, [])

    def test_gnome_single_display(self):
        env = make_env(compositor="mutter")
        fake = FakeRun({"gdctl": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.gnome_set_mode(env, "eDP-1", 1920, 1080,
                                                     59.94), (True, ""))
        self.assertEqual(fake.calls[0], [
            "gdctl", "set", "--logical-monitor", "--primary", "--monitor",
            "eDP-1", "--mode", "1920x1080@59.940"])

    def test_sway_and_hyprland_modelines(self):
        fake = FakeRun({"swaymsg": ""})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.sway_apply_modeline("eDP-1", "1 2 3"),
                             (True, ""))
        self.assertEqual(fake.calls[0],
                         ["swaymsg", "output eDP-1 modeline 1 2 3"])

        # Legacy Hyprland path.
        monitors = json.dumps([{"name": "eDP-1", "x": 1920, "y": 0,
                                "scale": 1.5}])
        fake = FakeRun(lambda cmd: "ok" if cmd[:2] == ["hyprctl", "keyword"]
                       else monitors)
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.hyprland_monitor("eDP-1", "mode-x"),
                             (True, ""))
        self.assertEqual(fake.calls[1],
                         ["hyprctl", "keyword", "monitor",
                          "eDP-1, mode-x, 1920x0, 1.5"])

        # Lua-config Hyprland: keyword refuses, eval succeeds.
        def lua(cmd):
            if cmd[:2] == ["hyprctl", "monitors"]:
                return monitors
            if cmd[:2] == ["hyprctl", "keyword"]:
                return "non-legacy config: use hyprctl eval"
            if cmd[:2] == ["hyprctl", "eval"]:
                return "ok"
            return None
        fake = FakeRun(lua)
        with mock.patch.object(backends, "run", fake):
            ok, msg = backends.hyprland_monitor("eDP-1", "1920x1080@60")
        self.assertTrue(ok, msg)
        eval_call = fake.calls[-1]
        self.assertEqual(eval_call[:2], ["hyprctl", "eval"])
        self.assertIn('hl.monitor({ output = "eDP-1", '
                      'mode = "1920x1080@60", position = "1920x0", '
                      'scale = 1.5 })', eval_call[2])

        # Both fail.
        fake = FakeRun(lambda cmd: "error: nope" if cmd[0] == "hyprctl"
                       else None)
        with mock.patch.object(backends, "run", fake):
            ok, msg = backends.hyprland_set_mode("eDP-1", 1920, 1080, 60)
        self.assertFalse(ok)
        self.assertIn("nope", msg)

    def test_hyprland_layout_fallback(self):
        with mock.patch.object(backends, "run", FakeRun({})):
            self.assertEqual(backends.hyprland_layout("eDP-1"), ("auto", 1.0))
        with mock.patch.object(backends, "run", FakeRun({"hyprctl": "bad"})):
            self.assertEqual(backends.hyprland_layout("eDP-1"), ("auto", 1.0))

    def test_hyprland_lua_config(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td}):
                self.assertFalse(backends.hyprland_lua_config(td))
                os.makedirs(os.path.join(td, "hypr"))
                open(os.path.join(td, "hypr", "hyprland.lua"), "w").close()
                self.assertTrue(backends.hyprland_lua_config(td))

    def test_lua_quote(self):
        self.assertEqual(backends._lua_quote('a"b\\c'), '"a\\"b\\\\c"')


class XrandrTests(unittest.TestCase):
    SAMPLE = """\
Screen 0: minimum 320 x 200, current 1920 x 1080, maximum 16384 x 16384
eDP-1 connected primary 1920x1080+0+0 (normal) 340mm x 190mm
   1920x1080     60.00*+  59.97
   1680x1050     59.95
DP-1 disconnected (normal left inverted right x axis y axis)
HDMI-A-1 connected 2560x1440+1920+0 (normal) 600mm x 340mm
   2560x1440     59.95*+
"""
    def test_current_and_exists(self):
        fake = FakeRun({"xrandr": self.SAMPLE})
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.xrandr_current_mode("eDP-1"),
                             ("1920x1080", "60.00"))
            self.assertEqual(backends.xrandr_current_mode("HDMI-A-1"),
                             ("2560x1440", "59.95"))
            self.assertIsNone(backends.xrandr_current_mode("DP-1"))
            self.assertIsNone(backends.xrandr_current_mode("NOPE"))
            self.assertIsNone(backends.xrandr_output_exists("eDP-1"))
            self.assertIsNone(backends.xrandr_output_exists("HDMI-A-1"))
            self.assertIn("not a connected output",
                          backends.xrandr_output_exists("DP-1"))
        with mock.patch.object(backends, "run", FakeRun({})):
            self.assertIsNone(backends.xrandr_current_mode("eDP-1"))
            self.assertIn("command not found",
                          backends.xrandr_output_exists("eDP-1"))

    def test_kscreen_switch_helpers(self):
        env = make_env()
        data = KWinHelperTests.state_json(
            "1", [(1, 1920, 1080, 60.0), (2, 2560, 1440, 120.0)])
        fake = FakeRun(lambda cmd: data if cmd[1:] == ["-j"] else "")
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.switch_to_mode_id(
                env, "eDP-1", 2560, 1440, 120.0, mode_id="2"), (True, ""))
        self.assertEqual(fake.calls[-1],
                         ["kscreen-doctor", "output.eDP-1.mode.2"])
        fake = FakeRun(lambda cmd: data if cmd[1:] == ["-j"] else "")
        with mock.patch.object(backends, "run", fake):
            self.assertEqual(backends.switch_to_mode_id(
                env, "eDP-1", 2560, 1440, 120.0), (True, ""))
        self.assertEqual(fake.calls[-1],
                         ["kscreen-doctor", "output.eDP-1.mode.2"])
        fake = FakeRun(lambda cmd: data if cmd[1:] == ["-j"] else "")
        with mock.patch.object(backends, "run", fake):
            ok, msg = backends.switch_to_mode_id(
                env, "eDP-1", 3840, 2160, 60.0)
        self.assertFalse(ok)
        self.assertIn("no 3840x2160 mode", msg)


class StretchTests(unittest.TestCase):
    def test_values_and_enum(self):
        self.assertEqual(stretch.VALUES["none"], 0)
        self.assertEqual(stretch.enum_value("FULL"), 1)
        self.assertEqual(stretch.enum_value("full_aspect"), 3)
        with self.assertRaises(ValueError):
            stretch.enum_value("bogus")

    def test_persistent_file_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "environment.d", "modelab-stretch.conf")
            self.assertIsNone(stretch.persistent_value(path))
            self.assertEqual(stretch.write_persistent("full", path=path), path)
            self.assertEqual(stretch.persistent_value(path), "FULL")
            with open(path) as f:
                text = f.read()
            self.assertIn("KWIN_DRM_FORCE_SCALING_MODE=FULL", text)
            self.assertIn("Managed by ModeLab", text)
            self.assertTrue(stretch.remove_persistent(path))
            self.assertFalse(stretch.remove_persistent(path))
            self.assertIsNone(stretch.persistent_value(path))
            with self.assertRaises(ValueError):
                stretch.write_persistent("NONSENSE", path=path)

    def test_persistent_path_uses_xdg_config_home(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": td}):
                self.assertEqual(
                    stretch.persistent_path(),
                    os.path.join(td, "environment.d",
                                 "modelab-stretch.conf"))
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": ""}):
                self.assertEqual(
                    stretch.persistent_path(td),
                    os.path.join(td, ".config", "environment.d",
                                 "modelab-stretch.conf"))

    def test_find_static_resolves_rip_relative_references(self):
        import re
        import struct
        # Build fake code with one false positive (engaged-value != 8)
        # and one real match.  Instruction offsets are chosen so the
        # 32-bit displacements are positive.
        code = bytearray(0x800)
        # False match at 0x100: 80 3d disp32 00, then 0f 84 ..., then
        # 4c 8b 05 disp32.
        false_at = 0x100
        false_engaged = 0x500
        false_value = 0x4F0          # difference 16, rejected
        code[false_at:false_at + 7] = (
            b"\x80\x3d" + struct.pack("<i", false_engaged - (false_at + 7))
            + b"\x00")
        code[false_at + 7:false_at + 13] = b"\x0f\x84\x01\x00\x00\x00"
        false_mov = false_at + 13
        code[false_mov:false_mov + 7] = (
            b"\x4c\x8b\x05"
            + struct.pack("<i", false_value - (false_mov + 7)))

        true_at = 0x300
        true_engaged = 0x600
        true_value = true_engaged - 8
        code[true_at:true_at + 7] = (
            b"\x80\x3d" + struct.pack("<i", true_engaged - (true_at + 7))
            + b"\x00")
        code[true_at + 7:true_at + 13] = b"\x0f\x84\x01\x00\x00\x00"
        true_mov = true_at + 13
        code[true_mov:true_mov + 7] = (
            b"\x4c\x8b\x05"
            + struct.pack("<i", true_value - (true_mov + 7)))

        self.assertEqual(stretch.find_static(bytes(code)),
                         (true_engaged, true_value))
        self.assertIsNone(stretch.find_static(bytes(0x100)))
        self.assertIsNone(stretch.find_static(bytes(code[:0x300])))

    def test_live_scripts_compile_and_reject_unsupported(self):
        for value in stretch.LIVE_SUPPORTED:
            script = stretch.build_live_patch_script(value)
            compile(script, f"stretch-{value}.py", "exec")
            self.assertIn(f"ENUM = {stretch.VALUES[value]}", script)
            self.assertIn("def main():", script)
        compile(stretch.build_live_unpatch_script(), "unpatch.py", "exec")
        with self.assertRaises(ValueError):
            stretch.build_live_patch_script("integer")


if __name__ == "__main__":
    unittest.main()
