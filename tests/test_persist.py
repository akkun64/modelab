"""Persistent EDID override tests.

The generated bash scripts are run for real against a fake filesystem
tree rooted in a temporary directory, with stubbed system tools
(systemctl, grub-mkconfig, dracut, ...) that record their calls.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import persist

TOOLS = ("systemctl", "udevadm", "grub-mkconfig", "grub2-mkconfig", "dracut",
         "mkinitcpio", "update-initramfs", "limine-update", "systemd-run",
         "setsid")
CONNECTORS = ("eDP-1", "DP-1")


class FakeSystem:
    """A throw-away filesystem with the paths persist.Layout expects."""

    def __init__(self, td, boot="grub", initramfs="dracut"):
        self.td = td
        self.log = os.path.join(td, "calls.log")
        self.stubbin = os.path.join(td, "stubbin")
        os.makedirs(self.stubbin)
        for tool in TOOLS:
            self._stub(tool)

        for d in ("etc/default", "etc/systemd/system",
                  "boot/loader/entries", "var/lib",
                  "sys/module/firmware_class/parameters",
                  "sys/module/drm/parameters", "sys/class/drm",
                  "sys/kernel/debug/dri/1"):
            os.makedirs(os.path.join(td, d), exist_ok=True)
        self.write("sys/module/firmware_class/parameters/path", "")
        self.write("sys/module/drm/parameters/edid_firmware", "")
        for conn in CONNECTORS:
            self.write(f"sys/class/drm/card1-{conn}/status", "connected\n")
            self.write(f"sys/class/drm/card1-{conn}/modes", "1920x1080\n")
            self.write(f"sys/kernel/debug/dri/1/{conn}/trigger_hotplug", "")
        self.write("sys/class/drm/card1/dev", "226:1\n")

        if boot == "grub":
            self.write("etc/default/grub",
                       'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n')
        elif boot == "limine":
            self.write("etc/default/limine", "KERNEL_CMDLINE[default]+=\"quiet\"\n")
        elif boot == "uki":
            self.write("etc/kernel/cmdline", "root=UUID=abc quiet\n")
        if initramfs == "mkinitcpio":
            self.write("etc/mkinitcpio.conf", "MODULES=()\n")
        elif initramfs == "dracut":
            os.makedirs(os.path.join(td, "etc/dracut.conf.d"), exist_ok=True)

        self.layout = persist.Layout(fs_root=td, sys_root=os.path.join(td, "sys"))
        self.edid_path = os.path.join(td, "source-edid.bin")
        with open(self.edid_path, "wb") as f:
            f.write(bytes(range(256)) * 2)

    def _stub(self, tool):
        path = os.path.join(self.stubbin, tool)
        with open(path, "w") as f:
            f.write(f'#!/bin/bash\necho "{tool} $*" >> "{self.log}"\nexit 0\n')
        os.chmod(path, 0o755)

    def write(self, relative, text):
        path = os.path.join(self.td, relative)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def read(self, relative):
        with open(os.path.join(self.td, relative)) as f:
            return f.read()

    def exists(self, relative):
        return os.path.exists(os.path.join(self.td, relative))

    def run(self, script):
        env = dict(os.environ)
        env["PATH"] = self.stubbin + ":" + env.get("PATH", "")
        env["MODELAB_SETTLE_DELAY"] = "0"
        return subprocess.run(["bash", "-c", script], text=True,
                               capture_output=True, env=env, timeout=30)

    def calls(self):
        try:
            with open(self.log) as f:
                return f.read()
        except OSError:
            return ""

    def clear_calls(self):
        open(self.log, "w").close()


class LayoutTests(unittest.TestCase):
    def test_default_paths_are_namespaced(self):
        layout = persist.Layout()
        self.assertEqual(layout.firmware_dir, "/var/lib/modelab/firmware/edid")
        self.assertEqual(layout.firmware_path("DP-1"),
                         "/var/lib/modelab/firmware/edid/modelab-DP-1.bin")
        self.assertEqual(persist.firmware_rel("DP-1"),
                         "edid/modelab-DP-1.bin")
        self.assertEqual(layout.unit_path,
                         "/etc/systemd/system/modelab-edid.service")
        self.assertEqual(layout.helper_path, "/var/lib/modelab/apply-edid.sh")
        self.assertEqual(layout.settings_path, "/etc/default/modelab")
        self.assertEqual(persist.firmware_path("eDP-1"),
                         layout.firmware_path("eDP-1"))
        self.assertEqual(persist.FIRMWARE_SEARCH_PATH,
                         "/var/lib/modelab/firmware")

    def test_rooted_layout_maps_every_path(self):
        layout = persist.Layout(fs_root="/tmp/root", sys_root="/tmp/root/sys")
        self.assertEqual(layout.firmware_dir,
                         "/tmp/root/var/lib/modelab/firmware/edid")
        self.assertEqual(layout.grub_default, "/tmp/root/etc/default/grub")
        self.assertEqual(layout.firmware_class_param,
                         "/tmp/root/sys/module/firmware_class/parameters/path")
        self.assertEqual(layout.debugfs_dri, "/tmp/root/sys/kernel/debug/dri")
        self.assertEqual(layout.firmware_rel("HDMI-A-1"),
                         "edid/modelab-HDMI-A-1.bin")

    def test_shell_quote(self):
        self.assertEqual(persist._q("plain"), "'plain'")
        self.assertEqual(persist._q("it's"), "'it'\"'\"'s'")
        self.assertEqual(persist._q("a b"), "'a b'")


class TextAndPlanTests(unittest.TestCase):
    def test_systemd_unit_text(self):
        unit = persist.systemd_unit_text()
        self.assertIn("Before=display-manager.service graphical.target", unit)
        self.assertIn("After=local-fs.target systemd-modules-load.service", unit)
        self.assertIn("Type=oneshot", unit)
        self.assertIn("EnvironmentFile=-/etc/default/modelab", unit)
        self.assertIn("ExecStart=/var/lib/modelab/apply-edid.sh", unit)
        self.assertIn("WantedBy=graphical.target", unit)
        self.assertIn(persist.SETTLE_VAR, persist.systemd_helper_text())
        self.assertIn(persist.PROBE_WAIT_VAR, persist.systemd_helper_text())

    def test_helper_and_hook_are_valid_shell(self):
        helper = persist.systemd_helper_text()
        res = subprocess.run(["bash", "-n"], input=helper, text=True,
                             capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("edid_firmware", helper)
        hook = persist._initramfs_hook_text(persist.Layout())
        res = subprocess.run(["sh", "-n"], input=hook, text=True,
                             capture_output=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("lib/firmware/edid", hook)

    def test_plan_systemd(self):
        steps = persist.describe_install_plan("DP-1", persist.METHOD_SYSTEMD)
        text = "\n".join(steps)
        self.assertIn("/var/lib/modelab/firmware/edid/modelab-DP-1.bin", text)
        self.assertIn("boot service", text)
        self.assertIn("not changed", text)
        self.assertIn("nothing in the boot path", text)

    def test_plan_cmdline_reports_bootloader_and_initramfs(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub", initramfs="dracut")
            text = "\n".join(persist.describe_install_plan(
                "DP-1", persist.METHOD_CMDLINE, fake.layout))
            self.assertIn("grub", text)
            self.assertIn("dracut", text)
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="none", initramfs="none")
            shutil.rmtree(os.path.join(td, "boot"))
            text = "\n".join(persist.describe_install_plan(
                "DP-1", persist.METHOD_CMDLINE, fake.layout))
            self.assertIn("no supported bootloader", text)
            self.assertIn("no supported tool", text)

    def test_unknown_method_rejected(self):
        with self.assertRaises(ValueError):
            persist.build_install_script("DP-1", "/tmp/x", "bogus")


class DetectionTests(unittest.TestCase):
    def test_bootloader_detection_order(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="limine")
            fake.write("etc/default/grub", "# also present\n")
            self.assertEqual(persist.detect_bootloader(fake.layout)[0],
                             "limine")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub")
            self.assertEqual(persist.detect_bootloader(fake.layout)[0], "grub")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="uki")
            self.assertEqual(persist.detect_bootloader(fake.layout)[0],
                             "systemd-boot-uki")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="none")
            self.assertEqual(persist.detect_bootloader(fake.layout)[0],
                             "systemd-boot")        # entries directory exists
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="none")
            shutil.rmtree(os.path.join(td, "boot"))
            self.assertEqual(persist.detect_bootloader(fake.layout)[0],
                             "unknown")

    def test_initramfs_detection(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, initramfs="mkinitcpio")
            self.assertEqual(persist.detect_initramfs(fake.layout)[0],
                             "mkinitcpio")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, initramfs="dracut")
            self.assertEqual(persist.detect_initramfs(fake.layout)[0], "dracut")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, initramfs="none")
            os.makedirs(os.path.join(td, "etc/initramfs-tools"))
            self.assertEqual(persist.detect_initramfs(fake.layout)[0],
                             "initramfs-tools")
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, initramfs="none")
            self.assertEqual(persist.detect_initramfs(fake.layout)[0], "none")

    def test_installed_connectors_and_method(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub")
            self.assertEqual(persist.installed_connectors(fake.layout), [])
            self.assertIsNone(persist.installed_method(fake.layout))
            os.makedirs(fake.layout.firmware_dir)
            for conn in ("DP-1", "eDP-1"):
                open(fake.layout.firmware_path(conn), "wb").close()
            self.assertEqual(persist.installed_connectors(fake.layout),
                             ["DP-1", "eDP-1"])
            os.makedirs(os.path.dirname(fake.layout.unit_path), exist_ok=True)
            open(fake.layout.unit_path, "w").close()
            self.assertEqual(persist.installed_method(fake.layout),
                             persist.METHOD_SYSTEMD)

    def test_active_on_cmdline(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td)
            fake.write("proc/cmdline",
                       "BOOT_IMAGE=/vmlinuz root=/dev/sda2 "
                       "drm.edid_firmware=DP-1:edid/modelab-DP-1.bin quiet\n")
            self.assertEqual(persist.active_on_cmdline(fake.layout),
                             "DP-1:edid/modelab-DP-1.bin")
            fake.write("proc/cmdline", "root=/dev/sda2 quiet\n")
            self.assertEqual(persist.active_on_cmdline(fake.layout), "")


class SystemdInstallTests(unittest.TestCase):
    def test_install_and_uninstall_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub")
            script = persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_SYSTEMD,
                layout=fake.layout)
            res = fake.run(script)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("boot service: installed and enabled", res.stdout)
            self.assertIn("override applied to the running system", res.stdout)
            self.assertIn("Your resolution is not changed", res.stdout)

            with open(fake.layout.firmware_path("eDP-1"), "rb") as f:
                self.assertEqual(f.read(), bytes(range(256)) * 2)
            self.assertTrue(os.path.isfile(fake.layout.unit_path))
            self.assertTrue(os.access(fake.layout.helper_path, os.X_OK))
            with open(fake.layout.unit_path) as f:
                self.assertIn("ExecStart=/", f.read())

            # The helper applied the override to the fake sysfs.
            self.assertEqual(
                fake.read("sys/module/drm/parameters/edid_firmware").strip(),
                "eDP-1:edid/modelab-eDP-1.bin")
            self.assertEqual(
                fake.read("sys/module/firmware_class/parameters/path"),
                fake.layout.firmware_search_path)
            calls = fake.calls()
            self.assertIn("systemctl daemon-reload", calls)
            self.assertIn("systemctl enable --quiet modelab-edid.service", calls)
            self.assertIn("udevadm settle --timeout=10", calls)
            # GRUB is not touched by the systemd method.
            self.assertNotIn("grub-mkconfig", calls)
            self.assertEqual(persist.installed_method(fake.layout),
                             persist.METHOD_SYSTEMD)

            fake.clear_calls()
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(os.path.exists(fake.layout.unit_path))
            self.assertFalse(os.path.exists(fake.layout.helper_path))
            self.assertEqual(persist.installed_connectors(fake.layout), [])
            self.assertIsNone(persist.installed_method(fake.layout))
            self.assertEqual(
                fake.read("sys/module/drm/parameters/edid_firmware"), "\n")
            calls = fake.calls()
            self.assertIn("systemctl disable --quiet modelab-edid.service",
                          calls)
            self.assertNotIn("grub-mkconfig", calls)
            self.assertNotIn("dracut", calls)

    def test_two_displays_share_one_parameter_value(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td)
            for conn in ("eDP-1", "DP-1"):
                res = fake.run(persist.build_install_script(
                    conn, fake.edid_path, persist.METHOD_SYSTEMD,
                    layout=fake.layout))
                self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(persist.installed_connectors(fake.layout),
                             ["DP-1", "eDP-1"])
            self.assertEqual(
                fake.read("sys/module/drm/parameters/edid_firmware").strip(),
                "DP-1:edid/modelab-DP-1.bin,eDP-1:edid/modelab-eDP-1.bin")

            # Removing one connector keeps the other's override working.
            res = fake.run(persist.build_uninstall_script("eDP-1",
                                                          fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(persist.installed_connectors(fake.layout),
                             ["DP-1"])
            self.assertTrue(os.path.exists(fake.layout.unit_path))
            self.assertEqual(
                fake.read("sys/module/drm/parameters/edid_firmware").strip(),
                "DP-1:edid/modelab-DP-1.bin")

            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(persist.installed_connectors(fake.layout), [])

    def test_install_without_apply_now_does_not_run_helper(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td)
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_SYSTEMD,
                apply_now=False, layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertTrue(os.path.exists(fake.layout.helper_path))
            self.assertNotIn("udevadm", fake.calls())
            self.assertEqual(
                fake.read("sys/module/drm/parameters/edid_firmware"), "")

    def test_install_missing_source_edid_fails(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td)
            missing = os.path.join(td, "nope.bin")
            res = fake.run(persist.build_install_script(
                "eDP-1", missing, persist.METHOD_SYSTEMD, layout=fake.layout))
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("missing or empty", res.stderr)
            self.assertEqual(persist.installed_connectors(fake.layout), [])


class CmdlineInstallTests(unittest.TestCase):
    def test_grub_install_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub", initramfs="dracut")
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            grub = fake.read("etc/default/grub")
            self.assertIn(persist.MARKER, grub)
            self.assertIn("GRUB_CMDLINE_LINUX_DEFAULT=\"$GRUB_CMDLINE_LINUX_DEFAULT "
                          "firmware_class.path=", grub)
            self.assertIn("drm.edid_firmware=eDP-1:edid/modelab-eDP-1.bin",
                          grub)
            with open(fake.layout.grub_default + ".modelab-backup") as f:
                self.assertEqual(f.read(),
                                 'GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"\n')
            dropin = fake.read("etc/dracut.conf.d/99-modelab.conf")
            self.assertIn("install_items+=", dropin)
            self.assertIn(fake.layout.firmware_path("eDP-1"), dropin)
            calls = fake.calls()
            self.assertIn("grub-mkconfig -o ", calls)
            self.assertIn("dracut --force --regenerate-all", calls)
            self.assertNotIn("systemctl", calls)
            self.assertEqual(persist.installed_method(fake.layout),
                             persist.METHOD_CMDLINE)

            # A re-install must not duplicate the managed lines.
            res = fake.run(persist.build_install_script(
                "DP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            grub = fake.read("etc/default/grub")
            self.assertEqual(grub.count(persist.MARKER), 1)
            # Both installed firmware files are listed in the single
            # drm.edid_firmware parameter (the kernel accepts a list).
            managed = grub.split("GRUB_CMDLINE_LINUX_DEFAULT=")[-1]
            self.assertEqual(grub.count("drm.edid_firmware="), 1)
            self.assertIn("drm.edid_firmware=DP-1:edid/modelab-DP-1.bin", managed)
            self.assertIn("eDP-1:edid/modelab-eDP-1.bin", managed)

            fake.clear_calls()
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            grub = fake.read("etc/default/grub")
            self.assertNotIn(persist.MARKER, grub)
            self.assertNotIn("drm.edid_firmware", grub)
            self.assertNotIn("firmware_class.path", grub)
            self.assertIn('GRUB_CMDLINE_LINUX_DEFAULT="quiet splash"', grub)
            self.assertFalse(os.path.exists(fake.layout.dracut_dropin))
            calls = fake.calls()
            self.assertIn("grub-mkconfig -o ", calls)
            self.assertIn("dracut --force --regenerate-all", calls)
            self.assertEqual(persist.installed_connectors(fake.layout), [])
            self.assertIsNone(persist.installed_method(fake.layout))

    def test_limine_install(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="limine")
            fake._stub("limine-update")
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            limine = fake.read("etc/default/limine")
            self.assertIn(persist.MARKER, limine)
            self.assertIn('KERNEL_CMDLINE[default]+=" firmware_class.path=',
                          limine)
            self.assertIn("drm.edid_firmware=eDP-1:edid/modelab-eDP-1.bin",
                          limine)
            self.assertIn("limine-update", fake.calls())
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn(persist.MARKER, fake.read("etc/default/limine"))
            self.assertNotIn("edid_firmware",
                             fake.read("etc/default/limine"))

    def test_systemd_boot_uki_install(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="uki")
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            cmdline = fake.read("etc/kernel/cmdline")
            self.assertTrue(cmdline.endswith("\n"))
            self.assertEqual(cmdline.count("\n"), 1)     # still one line
            self.assertIn("root=UUID=abc quiet ", cmdline)
            self.assertIn("drm.edid_firmware=eDP-1:edid/modelab-eDP-1.bin",
                          cmdline)
            self.assertIn("rebuild your UKI", res.stdout)
            with open(fake.layout.kernel_cmdline + ".modelab-backup") as f:
                self.assertEqual(f.read(), "root=UUID=abc quiet\n")
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            cmdline = fake.read("etc/kernel/cmdline")
            self.assertEqual(cmdline, "root=UUID=abc quiet\n")

    def test_systemd_boot_entry_files_install(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="none")
            entry = fake.write("boot/loader/entries/arch.conf",
                               "title Arch\nlinux /vmlinuz\n"
                               "options root=UUID=abc rw quiet\n")
            fallback = fake.write("boot/loader/entries/arch-fallback.conf",
                                  "title Fallback\noptions root=UUID=abc\n")
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("systemd-boot entries updated", res.stdout)
            text = fake.read("boot/loader/entries/arch.conf")
            self.assertIn("drm.edid_firmware=eDP-1:edid/modelab-eDP-1.bin", text)
            self.assertIn("firmware_class.path=", text)
            self.assertIn("options root=UUID=abc rw quiet ", text)
            self.assertEqual(text.count("\noptions "), 1)
            # The fallback entry is left alone.
            self.assertNotIn("edid_firmware",
                             fake.read("boot/loader/entries/arch-fallback.conf"))

    def test_no_supported_bootloader_warns_but_succeeds(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="none")
            shutil.rmtree(os.path.join(td, "boot"))
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("WARNING: no supported bootloader", res.stderr)
            self.assertIn("drm.edid_firmware=", res.stderr)
            self.assertTrue(os.path.exists(fake.layout.firmware_path("eDP-1")))

    def test_mkinitcpio_install_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub", initramfs="mkinitcpio")
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            dropin = fake.read("etc/mkinitcpio.conf.d/99-modelab.conf")
            self.assertIn("FILES+=(", dropin)
            self.assertIn(fake.layout.firmware_path("eDP-1"), dropin)
            self.assertIn("mkinitcpio -P", fake.calls())
            self.assertIn("initramfs: mkinitcpio rebuilt", res.stdout)
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(os.path.exists(fake.layout.mkinitcpio_dropin))

    def test_initramfs_tools_install_and_uninstall(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td, boot="grub", initramfs="none")
            os.makedirs(os.path.join(td, "etc/initramfs-tools"))
            res = fake.run(persist.build_install_script(
                "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                layout=fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            hook_path = fake.layout.initramfs_hook
            self.assertTrue(os.path.isfile(hook_path))
            with open(hook_path) as f:
                hook = f.read()
            self.assertIn("DESTDIR", hook)
            check = subprocess.run(["sh", "-n"], input=hook, text=True,
                                   capture_output=True)
            self.assertEqual(check.returncode, 0, check.stderr)
            self.assertIn("update-initramfs -u -k all", fake.calls())
            self.assertIn("update-initramfs rebuilt", res.stdout)
            res = fake.run(persist.build_uninstall_script(None, fake.layout))
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(os.path.exists(hook_path))

    def test_scripts_are_valid_bash(self):
        with tempfile.TemporaryDirectory() as td:
            fake = FakeSystem(td)
            for script in (
                    persist.build_install_script(
                        "eDP-1", fake.edid_path, persist.METHOD_SYSTEMD,
                        layout=fake.layout),
                    persist.build_install_script(
                        "eDP-1", fake.edid_path, persist.METHOD_CMDLINE,
                        layout=fake.layout),
                    persist.build_uninstall_script(None, fake.layout),
                    persist.build_uninstall_script("eDP-1", fake.layout)):
                res = subprocess.run(["bash", "-n"], input=script, text=True,
                                     capture_output=True)
                self.assertEqual(res.returncode, 0, res.stderr)


if __name__ == "__main__":
    unittest.main()
