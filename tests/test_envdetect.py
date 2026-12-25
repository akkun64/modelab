"""Tests for session/compositor detection, capability rules and parsers."""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import envdetect
from modelab.envdetect import Connector, Environment, Gpu


def make_env(**kwargs) -> Environment:
    base = dict(session_type="wayland", compositor="kwin",
                compositor_version=(6, 8, 0),
                gpus=[Gpu("card1", "amdgpu")])
    base.update(kwargs)
    return Environment(**base)


XRANDR_SAMPLE = """\
Screen 0: minimum 320 x 200, current 1920 x 1080, maximum 16384 x 16384
eDP-1 connected primary 1920x1080+0+0 (normal left inverted right x axis y axis) 340mm x 190mm
   1920x1080     60.00*+  59.97
   1680x1050     59.95
   1280x720      60.00
DP-1 disconnected (normal left inverted right x axis y axis)
HDMI-A-1 connected 2560x1440+1920+0 (normal left inverted right x axis y axis) 600mm x 340mm
   2560x1440     59.95*+
   1920x1080     60.00 +
   1920x1080i    60.00
"""

KSCREEN_SAMPLE = json.dumps({"outputs": [
    {"name": "eDP-1", "currentModeId": "2", "modes": [
        {"id": "1", "name": "1920x1080@60", "refreshRate": 60.0,
         "size": {"width": 1920, "height": 1080}},
        {"id": "2", "name": "1920x1080@75", "refreshRate": 74.97,
         "size": {"width": 1920, "height": 1080}}]},
    {"name": "DP-1", "currentModeId": "9", "modes": [
        {"id": "9", "name": "zero", "refreshRate": 0.0,
         "size": {"width": 1024, "height": 768}}]},
]})

SWAY_SAMPLE = json.dumps([
    {"name": "eDP-1", "current_mode": {"width": 1920, "height": 1080,
                                        "refresh": 59940}},
    {"name": "DP-1", "current_mode": None},
])

HYPR_SAMPLE = json.dumps([
    {"name": "eDP-1", "width": 1920, "height": 1080, "refreshRate": 59.999},
])


class SessionDetectionTests(unittest.TestCase):
    def test_wayland_environment_and_socket(self):
        got = envdetect.detect_session_type(
            {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"},
            socket_check=lambda: True, compositor_check=lambda: "kwin")
        self.assertEqual(got, "wayland")

    def test_wayland_display_without_socket_is_not_trusted(self):
        got = envdetect.detect_session_type(
            {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"},
            socket_check=lambda: False, compositor_check=lambda: "")
        self.assertEqual(got, "x11")

    def test_xdg_session_type_wayland(self):
        got = envdetect.detect_session_type(
            {"XDG_SESSION_TYPE": "wayland"}, socket_check=lambda: False,
            compositor_check=lambda: "")
        self.assertEqual(got, "wayland")

    def test_xwayland_is_not_mistaken_for_x11(self):
        # A launcher dropped WAYLAND_DISPLAY.  DISPLAY and even
        # XDG_SESSION_TYPE=x11 look like X11, but the user's compositor
        # is serving Wayland, so xrandr would only change XWayland.
        got = envdetect.detect_session_type(
            {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"},
            socket_check=lambda: True, compositor_check=lambda: "kwin")
        self.assertEqual(got, "wayland")

    def test_plain_x11(self):
        got = envdetect.detect_session_type(
            {"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"},
            socket_check=lambda: False, compositor_check=lambda: "")
        self.assertEqual(got, "x11")
        got = envdetect.detect_session_type(
            {"DISPLAY": ":0"}, socket_check=lambda: False,
            compositor_check=lambda: "")
        self.assertEqual(got, "x11")

    def test_unknown(self):
        self.assertEqual(envdetect.detect_session_type(
            {}, socket_check=lambda: False, compositor_check=lambda: ""),
            "unknown")
        self.assertEqual(envdetect.detect_session_type(
            {"WAYLAND_DISPLAY": "wayland-1"}, socket_check=lambda: False,
            compositor_check=lambda: "kwin"), "unknown")

    def test_wayland_socket_presence(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertFalse(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": td}))
            open(os.path.join(td, "wayland-1.lock"), "w").close()
            self.assertFalse(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": td}))          # lock file alone is not it
            open(os.path.join(td, "wayland-1"), "w").close()
            self.assertTrue(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": td}))
            self.assertTrue(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": td, "WAYLAND_DISPLAY": "wayland-1"}))
            # A named socket that does not exist falls back to scanning
            # the runtime directory (another Wayland socket may be used).
            self.assertTrue(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": td, "WAYLAND_DISPLAY": "wayland-9"}))
        with tempfile.TemporaryDirectory() as empty:
            self.assertFalse(envdetect.wayland_socket_present(
                {"XDG_RUNTIME_DIR": empty, "WAYLAND_DISPLAY": "wayland-9"}))


class VersionTests(unittest.TestCase):
    def test_version_tuple(self):
        self.assertEqual(envdetect.version_tuple("kwin 6.8.4"), (6, 8, 4))
        self.assertEqual(envdetect.version_tuple("Hyprland 0.55.0 built"),
                         (0, 55, 0))
        self.assertEqual(envdetect.version_tuple("6.12"), (6, 12))
        self.assertEqual(envdetect.version_tuple("no digits"), ())
        self.assertEqual(envdetect.version_tuple(None), ())
        self.assertEqual(envdetect.version_tuple(""), ())

    def test_compositor_version_uses_first_working_probe(self):
        calls = []

        def runner(cmd):
            calls.append(cmd[0])
            if cmd[:2] == ["kwin_wayland", "--version"]:
                return None
            if cmd[0] == "kwin_x11":
                return "kwin 6.8.4"
            return None

        self.assertEqual(envdetect.compositor_version("kwin", runner),
                         (6, 8, 4))
        self.assertEqual(calls, ["kwin_wayland", "kwin_x11"])

    def test_compositor_version_hyprland_from_hyprctl(self):
        def runner(cmd):
            if cmd[:2] == ["hyprctl", "version"]:
                return "Hyprland 0.55.0 built from branch main"
            return None

        self.assertEqual(envdetect.compositor_version("hyprland", runner),
                         (0, 55, 0))

    def test_compositor_version_unknown(self):
        self.assertEqual(envdetect.compositor_version("nonesuch", lambda c: None),
                         ())


class CompositorDetectionTests(unittest.TestCase):
    def detect(self, env, session="wayland", running=lambda: "",
               version=lambda name: (1, 2, 3)):
        return envdetect.detect_compositor(
            env, session, running=running, version_of=version)

    def test_desktop_variables(self):
        self.assertEqual(self.detect({"XDG_CURRENT_DESKTOP": "KDE"})[0], "kwin")
        self.assertEqual(self.detect({"XDG_CURRENT_DESKTOP": "GNOME"})[0],
                         "mutter")
        self.assertEqual(self.detect({"XDG_CURRENT_DESKTOP": "COSMIC"})[0],
                         "cosmic")
        self.assertEqual(self.detect({"XDG_CURRENT_DESKTOP": "sway"})[0],
                         "sway")
        self.assertEqual(self.detect({"SWAYSOCK": "/run/sway.sock"})[0], "sway")
        self.assertEqual(
            self.detect({"HYPRLAND_INSTANCE_SIGNATURE": "sig"})[0], "hyprland")
        self.assertEqual(self.detect({"XDG_CURRENT_DESKTOP": "labwc"})[0],
                         "labwc")

    def test_hyprland_beats_other_markers(self):
        got = self.detect({"XDG_CURRENT_DESKTOP": "KDE",
                           "HYPRLAND_INSTANCE_SIGNATURE": "sig"})
        self.assertEqual(got[0], "hyprland")

    def test_version_is_looked_up(self):
        name, version = self.detect({"XDG_CURRENT_DESKTOP": "KDE"})
        self.assertEqual((name, version), ("kwin", (1, 2, 3)))

    def test_fallback_to_running_process(self):
        self.assertEqual(
            self.detect({}, session="wayland", running=lambda: "kwin")[0],
            "kwin")
        self.assertEqual(
            self.detect({}, session="wayland", running=lambda: "")[0],
            "unknown")

    def test_x11_session(self):
        self.assertEqual(self.detect({}, session="x11")[0], "x11")


class CapabilityTests(unittest.TestCase):
    def test_x11_supports_everything(self):
        env = make_env(session_type="x11", compositor="x11",
                       compositor_version=())
        for standard in ("cvt", "cvt-rb", "cvt-rb2", "gtf", "manual"):
            self.assertEqual(env.native_method(standard), "x11")
            self.assertEqual(env.delivery_method(standard), "x11")

    def test_kwin_6_6_plus_supports_cvt_and_cvt_rb_only(self):
        env = make_env(compositor_version=(6, 6, 0))
        self.assertEqual(env.native_method("cvt"), "kwin")
        self.assertEqual(env.native_method("cvt-rb"), "kwin")
        self.assertIsNone(env.native_method("cvt-rb2"))
        self.assertIsNone(env.native_method("gtf"))
        self.assertEqual(env.delivery_method("cvt-rb2"), "edid")
        self.assertIn("CVT-RBv2", env.why_not_native("cvt-rb2"))
        self.assertIn("KWin cannot generate", env.why_not_native("gtf"))

    def test_kwin_before_6_6_cannot_add_modes(self):
        env = make_env(compositor_version=(6, 5, 9))
        self.assertFalse(env.kde_custom_modes_available)
        for standard in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
            self.assertIsNone(env.native_method(standard))
        self.assertIn("6.6", env.why_not_native("cvt"))

    def test_kwin_version_edges(self):
        self.assertTrue(make_env(compositor_version=(6, 6)
                                 ).kde_custom_modes_available)
        self.assertTrue(make_env(compositor_version=(6, 6, 1)
                                 ).kde_custom_modes_available)
        self.assertTrue(make_env(compositor_version=(7, 0)
                                 ).kde_custom_modes_available)
        self.assertFalse(make_env(compositor_version=()
                                  ).kde_custom_modes_available)

    def test_sway_and_hyprland_accept_full_modelines(self):
        for name in ("sway", "hyprland"):
            env = make_env(compositor=name)
            for standard in ("cvt", "cvt-rb", "cvt-rb2", "gtf", "manual"):
                self.assertEqual(env.native_method(standard), name)

    def test_other_wlroots_only_cvt(self):
        env = make_env(compositor="labwc")
        self.assertEqual(env.native_method("cvt"), "wlroots")
        for standard in ("cvt-rb", "cvt-rb2", "gtf"):
            self.assertIsNone(env.native_method(standard))
        self.assertIn("wlr-randr", env.why_not_native("cvt-rb2"))

    def test_gnome_cosmic_and_unknown_need_edid(self):
        for name in ("mutter", "cosmic", "weston"):
            env = make_env(compositor=name)
            for standard in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
                self.assertIsNone(env.native_method(standard))
            self.assertEqual(env.delivery_method("cvt"), "edid")
            self.assertTrue(env.why_not_native("cvt"))

    def test_nvidia_on_wayland_never_uses_native_modes(self):
        env = make_env(compositor="sway", gpus=[Gpu("card0", "nvidia")])
        self.assertTrue(env.has_nvidia)
        for standard in ("cvt", "cvt-rb", "cvt-rb2", "gtf"):
            self.assertIsNone(env.native_method(standard))
        self.assertIn("NVIDIA", env.why_not_native("cvt"))

    def test_nvidia_edid_override_requirements(self):
        ok = make_env(nvidia_version=(535, 113), kernel_version=(6, 2, 0),
                      nvidia_drm_modeset=True)
        self.assertTrue(ok.nvidia_edid_override_ok)
        self.assertFalse(make_env(nvidia_version=(530,),
                                  kernel_version=(6, 2, 0),
                                  nvidia_drm_modeset=True
                                  ).nvidia_edid_override_ok)
        self.assertFalse(make_env(nvidia_version=(535,),
                                  kernel_version=(6, 1, 0),
                                  nvidia_drm_modeset=True
                                  ).nvidia_edid_override_ok)
        self.assertFalse(make_env(nvidia_version=(535,),
                                  kernel_version=(6, 2, 0),
                                  nvidia_drm_modeset=False
                                  ).nvidia_edid_override_ok)

    def test_drivers_and_connected(self):
        env = make_env(gpus=[Gpu("card0", "nvidia"), Gpu("card1", "i915"),
                             Gpu("card2", "nvidia")],
                       connectors=[Connector("card0", "DP-1", "connected"),
                                   Connector("card0", "DP-2", "disconnected")])
        self.assertEqual(env.drivers, ["i915", "nvidia"])
        self.assertEqual([c.name for c in env.connected_connectors()], ["DP-1"])


class CurrentModeParserTests(unittest.TestCase):
    def test_xrandr_current(self):
        self.assertEqual(
            envdetect.parse_xrandr_current("eDP-1", XRANDR_SAMPLE),
            (1920, 1080, 60.0))
        self.assertEqual(
            envdetect.parse_xrandr_current("HDMI-A-1", XRANDR_SAMPLE),
            (2560, 1440, 59.95))
        self.assertIsNone(
            envdetect.parse_xrandr_current("DP-1", XRANDR_SAMPLE))
        self.assertIsNone(
            envdetect.parse_xrandr_current("NOPE-1", XRANDR_SAMPLE))
        self.assertIsNone(envdetect.parse_xrandr_current("eDP-1", ""))

    def test_xrandr_outputs(self):
        names = envdetect.parse_xrandr_outputs(XRANDR_SAMPLE)
        self.assertEqual(names, ["eDP-1", "HDMI-A-1"])

    def test_kscreen_current(self):
        self.assertEqual(envdetect.parse_kscreen_current("eDP-1",
                                                         KSCREEN_SAMPLE),
                         (1920, 1080, 74.97))
        # The parser reports what the compositor says; current_mode()
        # rejects 0 Hz afterwards.
        self.assertEqual(envdetect.parse_kscreen_current("DP-1",
                                                         KSCREEN_SAMPLE),
                         (1024, 768, 0.0))
        self.assertIsNone(envdetect.parse_kscreen_current("eDP-1", "not json"))
        self.assertIsNone(envdetect.parse_kscreen_current("DP-2",
                                                          KSCREEN_SAMPLE))

    def test_sway_current(self):
        self.assertEqual(envdetect.parse_sway_current("eDP-1", SWAY_SAMPLE),
                         (1920, 1080, 59.94))
        self.assertIsNone(envdetect.parse_sway_current("DP-1", SWAY_SAMPLE))
        self.assertIsNone(envdetect.parse_sway_current("eDP-1", "{"))

    def test_hyprland_current(self):
        self.assertEqual(
            envdetect.parse_hyprland_current("eDP-1", HYPR_SAMPLE),
            (1920, 1080, 59.999))
        self.assertIsNone(envdetect.parse_hyprland_current("DP-1", HYPR_SAMPLE))

    def test_wlr_randr_current(self):
        text = (
            'eDP-1 "CMN 1562 (eDP-1)"\n'
            "  Enabled: yes\n"
            "  Modes:\n"
            "    1920x1080 px, 60.000000 Hz (preferred)\n"
            "    1280x720 px, 59.999001 Hz (current)\n"
            'HDMI-A-1 "Dell"\n'
            "  Modes:\n"
            "    2560x1440 px, 59.951000 Hz (current, preferred)\n"
        )
        self.assertEqual(envdetect.parse_wlr_randr_current("eDP-1", text),
                         (1280, 720, 59.999001))
        self.assertEqual(envdetect.parse_wlr_randr_current("HDMI-A-1", text),
                         (2560, 1440, 59.951))
        self.assertIsNone(envdetect.parse_wlr_randr_current("DP-1", text))

    def test_current_mode_dispatch(self):
        env = make_env(compositor_version=(6, 8, 4))
        seen = []

        def runner(cmd):
            seen.append(cmd)
            if cmd[0] == "kscreen-doctor":
                return KSCREEN_SAMPLE
            return None

        self.assertEqual(envdetect.current_mode(env, "eDP-1", runner),
                         (1920, 1080, 74.97))
        self.assertEqual(seen[0], ["kscreen-doctor", "-j"])
        # 0 Hz (virtual displays) is rejected.
        self.assertIsNone(envdetect.current_mode(env, "DP-1", runner))

    def test_current_mode_x11(self):
        env = make_env(session_type="x11", compositor="x11",
                       compositor_version=())
        seen = []

        def runner(cmd):
            seen.append(cmd)
            return XRANDR_SAMPLE

        self.assertEqual(envdetect.current_mode(env, "HDMI-A-1", runner),
                         (2560, 1440, 59.95))
        self.assertEqual(seen[0], ["xrandr", "-q"])

    def test_current_mode_sway_hypr_wlr(self):
        env = make_env(compositor="sway")
        self.assertEqual(
            envdetect.current_mode(env, "eDP-1", lambda cmd: SWAY_SAMPLE),
            (1920, 1080, 59.94))
        env = make_env(compositor="hyprland")
        self.assertEqual(
            envdetect.current_mode(env, "eDP-1", lambda cmd: HYPR_SAMPLE),
            (1920, 1080, 59.999))
        env = make_env(compositor="labwc")
        text = "eDP-1 \"x\"\n    1280x720 px, 60.000000 Hz (current)\n"
        self.assertEqual(envdetect.current_mode(env, "eDP-1", lambda cmd: text),
                         (1280, 720, 60.0))


class SysfsAndOutputTests(unittest.TestCase):
    def _fake_sysfs(self, td):
        card = os.path.join(td, "card0")
        os.makedirs(os.path.join(card, "device"))
        os.symlink("../../../bus/pci/drivers/amdgpu",
                   os.path.join(card, "device", "driver"))
        with open(os.path.join(card, "dev"), "w") as f:
            f.write("226:0\n")

        dp = os.path.join(td, "card0-DP-1")
        os.makedirs(dp)
        with open(os.path.join(dp, "status"), "w") as f:
            f.write("connected\n")
        with open(os.path.join(dp, "enabled"), "w") as f:
            f.write("enabled\n")
        with open(os.path.join(dp, "modes"), "w") as f:
            f.write("1920x1080\n1280x720\n")
        with open(os.path.join(dp, "edid"), "wb") as f:
            f.write(bytes(128))

        hdmi = os.path.join(td, "card0-HDMI-A-1")
        os.makedirs(hdmi)
        with open(os.path.join(hdmi, "status"), "w") as f:
            f.write("disconnected\n")
        with open(os.path.join(hdmi, "modes"), "w") as f:
            f.write("")

        os.makedirs(os.path.join(td, "card0-Writeback-1"))
        with open(os.path.join(td, "card0-Writeback-1", "status"), "w") as f:
            f.write("unknown\n")

    def test_list_gpus_and_connectors(self):
        with tempfile.TemporaryDirectory() as td:
            self._fake_sysfs(td)
            gpus = envdetect.list_gpus(td)
            self.assertEqual(gpus, [Gpu("card0", "amdgpu")])
            connectors = envdetect.list_connectors(td)
            names = [c.name for c in connectors]
            self.assertEqual(names, ["DP-1", "HDMI-A-1"])   # writeback skipped
            dp = connectors[0]
            self.assertEqual(dp.card, "card0")
            self.assertEqual(dp.sysfs_name, "card0-DP-1")
            self.assertEqual(dp.status, "connected")
            self.assertEqual(dp.enabled, "enabled")
            self.assertTrue(dp.has_edid)
            self.assertEqual(dp.modes, ("1920x1080", "1280x720"))
            self.assertTrue(dp.is_connected)
            hdmi = connectors[1]
            self.assertFalse(hdmi.has_edid)
            self.assertFalse(hdmi.is_connected)
            self.assertEqual(envdetect.drm_minor("card0", sysfs=td), 0)

    def test_drm_minor_falls_back_to_card_number(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(envdetect.drm_minor("card3", sysfs=td), 3)
            with self.assertRaises(ValueError):
                envdetect.drm_minor("notacard", sysfs=td)

    def test_find_connector(self):
        c1 = Connector("card0", "eDP-1", "connected")
        c2 = Connector("card0", "DP-1", "disconnected")
        env = make_env(connectors=[c1, c2])
        self.assertIs(envdetect.find_connector(env, "eDP-1"), c1)
        # NVIDIA X11 names can differ from DRM names; when there is only
        # one connected display, an unfamiliar xrandr name maps to it.
        self.assertIs(envdetect.find_connector(env, "DP-0"), c1)
        c3 = Connector("card0", "HDMI-A-1", "connected")
        env.connectors.append(c3)
        # With two connected displays an unknown name is ambiguous.
        self.assertIsNone(envdetect.find_connector(env, "DP-0"))
        self.assertIs(envdetect.find_connector(env, "eDP-1"), c1)
        self.assertIs(envdetect.find_connector(env, "HDMI-A-1"), c3)

    def test_list_outputs_x11_prefers_xrandr(self):
        env = make_env(session_type="x11", compositor="x11",
                       compositor_version=(),
                       connectors=[Connector("card0", "DP-1", "connected")])
        self.assertEqual(
            envdetect.list_outputs(env, lambda cmd: XRANDR_SAMPLE),
            ["eDP-1", "HDMI-A-1"])

    def test_list_outputs_wayland_connected_first(self):
        env = make_env(
            connectors=[Connector("card1", "DP-1", "disconnected"),
                        Connector("card1", "HDMI-A-1", "connected"),
                        Connector("card1", "eDP-1", "connected")])
        self.assertEqual(envdetect.list_outputs(env, lambda cmd: None),
                         ["HDMI-A-1", "eDP-1", "DP-1"])

    def test_capability_text(self):
        cases = [
            make_env(session_type="x11", compositor="x11",
                     compositor_version=()),
            make_env(session_type="x11", compositor="x11",
                     compositor_version=(), gpus=[Gpu("card0", "nvidia")]),
            make_env(),
            make_env(compositor_version=(6, 5, 0)),
            make_env(compositor="sway"),
            make_env(compositor="mutter"),
            make_env(compositor="labwc"),
            make_env(compositor="cosmic"),
            make_env(gpus=[Gpu("card0", "nvidia")], nvidia_version=(535,),
                     kernel_release="6.8.0", kernel_version=(6, 8),
                     nvidia_drm_modeset=True),
            make_env(gpus=[Gpu("card0", "nvidia")], nvidia_version=(520,),
                     kernel_release="6.1.0", kernel_version=(6, 1)),
            make_env(session_type="unknown", compositor="unknown",
                     compositor_version=()),
        ]
        for env in cases:
            with self.subTest(env=(env.session_type, env.compositor,
                                   env.nvidia_version)):
                text = envdetect.describe_capabilities(env)
                self.assertIsInstance(text, str)
                self.assertGreater(len(text), 20)

    def test_environment_summary(self):
        text = envdetect.environment_summary(make_env())
        self.assertIn("WAYLAND", text)
        self.assertIn("kwin 6.8.0", text)
        self.assertIn("amdgpu", text)

    def test_detect_runs_and_is_coherent(self):
        env = envdetect.detect()
        self.assertIn(env.session_type, ("x11", "wayland", "unknown"))
        self.assertIsInstance(env.gpus, list)
        self.assertIsInstance(env.connectors, list)
        self.assertIsInstance(env.kernel_version, tuple)
        for c in env.connectors:
            self.assertTrue(c.card.startswith("card"))
            self.assertIn(c.status, ("connected", "disconnected", "unknown"))
        self.assertIsInstance(envdetect.describe_capabilities(env), str)


if __name__ == "__main__":
    unittest.main()
