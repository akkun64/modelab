"""Runtime EDID override (debugfs) script tests, run against fake sysfs."""

import os
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import override

EDID = bytes((i * 7 + 3) & 0xFF for i in range(256))


def fake_environment(td):
    dri = os.path.join(td, "dri")
    dbg = os.path.join(dri, "1", "eDP-1")
    os.makedirs(dbg)
    override_file = os.path.join(dbg, "edid_override")
    hotplug_file = os.path.join(dbg, "trigger_hotplug")
    open(override_file, "wb").close()
    with open(hotplug_file, "w") as f:
        f.write("0\n")

    sysfs_root = os.path.join(td, "sys")
    sysfs = os.path.join(sysfs_root, "card1-eDP-1")
    os.makedirs(sysfs)
    with open(os.path.join(sysfs, "status"), "w") as f:
        f.write("connected\n")

    run_dir = os.path.join(td, "run")
    os.makedirs(run_dir)

    edid_path = os.path.join(td, "edid.bin")
    with open(edid_path, "wb") as f:
        f.write(EDID)

    paths = dict(minor=1, debugfs_root=dri, sysfs_root=sysfs_root,
                 run_dir=run_dir)
    return dbg, override_file, hotplug_file, sysfs, run_dir, edid_path, paths


def run_script(script, sync=True, wait=True):
    env = dict(os.environ)
    if sync:
        env["MODELAB_WATCHDOG_SYNC"] = "1"
    else:
        env.pop("MODELAB_WATCHDOG_SYNC", None)
    proc = subprocess.Popen(["bash", "-c", script], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            env=env)
    if wait:
        out, err = proc.communicate(timeout=20)
        return proc.returncode, out, err
    return proc


class OverrideScriptTests(unittest.TestCase):
    def test_generated_scripts_are_valid_bash(self):
        scripts = [
            override.build_test_script("card1", "eDP-1", "/tmp/x.bin", 30),
            override.build_revert_script("card1", "eDP-1"),
            override.build_keep_script("eDP-1"),
        ]
        for script in scripts:
            res = subprocess.run(["bash", "-n"], input=script, text=True,
                                 capture_output=True)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_test_script_applies_and_watchdog_reverts(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            script = override.build_test_script(
                "card1", "eDP-1", edid_path, hold_seconds=1, **paths)
            rc, out, err = run_script(script)
            self.assertEqual(rc, 0, err)
            self.assertIn("override active on eDP-1", out)
            self.assertIn("auto-revert armed: 1 seconds", out)
            # The watchdog ran after one second and reverted with the
            # exact bytes "reset" (no trailing newline).
            with open(ov, "rb") as f:
                self.assertEqual(f.read(), b"reset")
            with open(hp) as f:
                self.assertEqual(f.read().strip(), "1")

    def test_watchdog_reverts_via_sysfs_when_no_trigger_hotplug(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            os.remove(hp)
            status = os.path.join(sysfs, "status")
            script = override.build_test_script(
                "card1", "eDP-1", edid_path, hold_seconds=1, **paths)
            rc, out, err = run_script(script)
            self.assertEqual(rc, 0, err)
            with open(ov, "rb") as f:
                self.assertEqual(f.read(), b"reset")
            with open(status) as f:
                self.assertEqual(f.read().strip(), "detect")

    def test_keep_flag_stops_the_watchdog_from_reverting(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            script = override.build_test_script(
                "card1", "eDP-1", edid_path, hold_seconds=5, **paths)
            proc = run_script(script, sync=True, wait=False)
            try:
                # Wait until the override has been written.
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    with open(ov, "rb") as f:
                        if f.read() == EDID:
                            break
                    time.sleep(0.05)
                else:
                    self.fail("override was never applied")
                keep_path = override.keep_flag_path("eDP-1", run_dir)
                res = run_script(override.build_keep_script("eDP-1", run_dir),
                                 sync=True)
                self.assertEqual(res[0], 0, res[2])
                self.assertTrue(os.path.exists(keep_path))
                out, err = proc.communicate(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            self.assertEqual(proc.returncode, 0, err)
            # Kept: the override is still in place, and the watchdog used
            # up the keep flag.
            with open(ov, "rb") as f:
                self.assertEqual(f.read(), EDID)
            self.assertFalse(os.path.exists(keep_path))

    def test_revert_script_writes_reset_and_reprobes(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            with open(ov, "wb") as f:
                f.write(EDID)
            with open(hp, "w") as f:
                f.write("0\n")
            script = override.build_revert_script(
                "card1", "eDP-1", minor=1, debugfs_root=paths["debugfs_root"],
                sysfs_root=paths["sysfs_root"])
            rc, out, err = run_script(script)
            self.assertEqual(rc, 0, err)
            self.assertIn("override reverted on eDP-1", out)
            with open(ov, "rb") as f:
                self.assertEqual(f.read(), b"reset")
            with open(hp) as f:
                self.assertEqual(f.read().strip(), "1")

    def test_missing_debugfs_override_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            os.remove(ov)
            script = override.build_test_script(
                "card1", "eDP-1", edid_path, hold_seconds=1, **paths)
            rc, out, err = run_script(script)
            self.assertEqual(rc, 1)
            self.assertIn("not available", err)

    def test_missing_edid_file_fails_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            dbg, ov, hp, sysfs, run_dir, edid_path, paths = \
                fake_environment(td)
            os.remove(edid_path)
            script = override.build_test_script(
                "card1", "eDP-1", edid_path, hold_seconds=1, **paths)
            rc, out, err = run_script(script)
            self.assertEqual(rc, 1)
            self.assertIn("missing or empty", err)

    def test_paths_and_quoting(self):
        self.assertEqual(
            override.debugfs_connector_dir("card1", "DP-1", minor=0),
            "/sys/kernel/debug/dri/0/DP-1")
        self.assertEqual(override.keep_flag_path("eDP-1", "/run"),
                         "/run/modelab-keep-eDP-1")
        self.assertEqual(override._shell_quote("it's"), "'it'\"'\"'s'")
        self.assertEqual(override._shell_quote("plain"), "'plain'")
        self.assertTrue(override.debugfs_available("/tmp"))
        self.assertFalse(override.debugfs_available("/nonexistent-dir-xyz"))


if __name__ == "__main__":
    unittest.main()
