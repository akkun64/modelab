"""Timing engine tests.

CVT and CVT-RB are compared against the system's libxcvt (the library
behind cvt(1), KWin and Mutter) when libxcvt 0.1.3 or newer is installed;
older 0.1.2 builds use legacy CVT rounding and are skipped.  Set
MODELAB_LIBXCVT to compare against a specific libxcvt shared library.
GTF and CVT-RBv2 are checked against reference modelines and their own
invariants.
"""

import ctypes
import ctypes.util
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import timings


def _values(ml):
    return (ml.hdisplay, ml.hsync_start, ml.hsync_end, ml.htotal,
            ml.vdisplay, ml.vsync_start, ml.vsync_end, ml.vtotal)


class _XcvtInfo(ctypes.Structure):
    _fields_ = [
        ("hdisplay", ctypes.c_uint32),
        ("vdisplay", ctypes.c_uint32),
        ("vrefresh", ctypes.c_float),
        ("hsync", ctypes.c_float),
        ("dot_clock", ctypes.c_uint64),
        ("hsync_start", ctypes.c_uint16),
        ("hsync_end", ctypes.c_uint16),
        ("htotal", ctypes.c_uint16),
        ("vsync_start", ctypes.c_uint16),
        ("vsync_end", ctypes.c_uint16),
        ("vtotal", ctypes.c_uint16),
        ("mode_flags", ctypes.c_uint32),
    ]


def _load_xcvt():
    name = (os.environ.get("MODELAB_LIBXCVT")
            or ctypes.util.find_library("xcvt") or "libxcvt.so.0")
    try:
        lib = ctypes.CDLL(name)
    except OSError:
        return None
    lib.libxcvt_gen_mode_info.argtypes = [
        ctypes.c_int, ctypes.c_int, ctypes.c_float,
        ctypes.c_bool, ctypes.c_bool]
    lib.libxcvt_gen_mode_info.restype = ctypes.POINTER(_XcvtInfo)
    return lib


class KnownTimingTests(unittest.TestCase):
    def test_cvt_1080p60_matches_xorg_reference(self):
        # cvt 1920 1080 60
        ml = timings.cvt(1920, 1080, 60)
        self.assertEqual(ml.clock_khz, 173000)
        self.assertEqual(_values(ml), (1920, 2048, 2248, 2576,
                                       1080, 1083, 1088, 1120))
        self.assertEqual(ml.flags, "-hsync +vsync")

    def test_cvt_rb_1080p60_matches_xorg_reference(self):
        # cvt -r 1920 1080 60
        ml = timings.cvt_rb(1920, 1080, 60)
        self.assertEqual(ml.clock_khz, 138500)
        self.assertEqual(_values(ml), (1920, 1968, 2000, 2080,
                                       1080, 1083, 1088, 1111))
        self.assertEqual(ml.flags, "+hsync -vsync")

    def test_cvt_rb_1080p71_overclocking_guide(self):
        # 71 * 1117 * 2080 kHz = 164.96 MHz, floored to 250 kHz steps.
        ml = timings.cvt_rb(1920, 1080, 71)
        self.assertEqual(ml.vtotal, 1117)
        self.assertEqual(ml.htotal, 2080)
        self.assertEqual(ml.clock_khz, 164750)

    def test_cvt_uses_libxcvt_013_rounding(self):
        # libxcvt 0.1.3: horizontal sync width is 8% of htotal rounded down
        # to a multiple of 8 (0.1.2 rounded the start edge up instead).
        ml = timings.cvt(640, 480, 60)
        self.assertEqual(ml.clock_khz, 23750)
        self.assertEqual(_values(ml), (640, 656, 720, 800,
                                       480, 483, 487, 500))
        self.assertEqual(ml.flags, "-hsync +vsync")
        # Low refresh rate clamps sync + back porch to vsync + 6 lines.
        ml = timings.cvt(640, 480, 23.976)
        self.assertEqual(ml.clock_khz, 9250)
        self.assertEqual(_values(ml), (640, 656, 720, 800,
                                       480, 483, 487, 493))
        # Wide 4K mode: 8% of 5712 is 456.96, sync width becomes 456.
        ml = timings.cvt(4096, 2160, 85)
        self.assertEqual(ml.clock_khz, 1101500)
        self.assertEqual(_values(ml), (4096, 4448, 4904, 5712,
                                       2160, 2163, 2173, 2270))

    def test_cvt_1366_and_1360_both_use_fwxga_quirk(self):
        ml = timings.cvt(1366, 768, 60)
        self.assertEqual(ml.hdisplay, 1366)
        self.assertEqual(ml.clock_khz, 84750)
        self.assertEqual(_values(ml), (1366, 1431, 1567, 1776,
                                       768, 771, 781, 798))
        same = timings.cvt(1360, 768, 60)
        self.assertEqual(_values(same), _values(ml))
        rb = timings.cvt_rb(1366, 768, 60)
        self.assertEqual(rb.hdisplay, 1366)

    def test_cvt_rb2_reproduces_samsung_s95b_4k144(self):
        # Known-good community modeline for the Samsung S95B at 4K@144.
        ml = timings.cvt_rb2(3840, 2160, 144)
        self.assertEqual(ml.clock_khz, 1306206)
        self.assertEqual(_values(ml), (3840, 3848, 3880, 3920,
                                       2160, 2300, 2308, 2314))
        self.assertEqual(ml.flags, "+hsync -vsync")

    def test_cvt_rb2_1080p60(self):
        ml = timings.cvt_rb2(1920, 1080, 60)
        self.assertEqual(ml.clock_khz, 133320)
        self.assertEqual(_values(ml), (1920, 1928, 1960, 2000,
                                       1080, 1097, 1105, 1111))
        self.assertEqual(ml.flags, "+hsync -vsync")

    def test_gtf_matches_reference_modelines(self):
        cases = [
            ((1024, 768, 75),
             "81.80 1024 1080 1192 1360 768 769 772 802 -hsync +vsync"),
            ((1280, 1024, 60),
             "108.88 1280 1360 1496 1712 1024 1025 1028 1060 -hsync +vsync"),
            ((1920, 1080, 60),
             "172.80 1920 2040 2248 2576 1080 1081 1084 1118 -hsync +vsync"),
        ]
        for (w, h, r), expected in cases:
            with self.subTest(w=w, h=h, r=r):
                self.assertEqual(timings.gtf(w, h, r).timing_string(), expected)

    def test_gtf_blanking_is_generous_enough_for_a_crt(self):
        crt = timings.gtf(1024, 768, 75)
        rb = timings.cvt_rb2(1024, 768, 75)
        self.assertGreater(crt.htotal - crt.hdisplay,
                           2 * (rb.htotal - rb.hdisplay))
        self.assertGreater(crt.vtotal - crt.vdisplay, rb.vtotal - rb.vdisplay)

    def test_rb2_invariants(self):
        cases = [(1920, 1080, 75), (2560, 1440, 165), (3840, 2160, 120),
                 (1366, 768, 60), (5120, 1440, 90), (1920, 1080, 59.94)]
        for w, h, r in cases:
            with self.subTest(w=w, h=h, r=r):
                ml = timings.cvt_rb2(w, h, r)
                self.assertEqual(ml.htotal - ml.hdisplay, 80)
                self.assertEqual(ml.hsync_start - ml.hdisplay, 8)
                self.assertEqual(ml.hsync_end - ml.hsync_start, 32)
                self.assertEqual(ml.vsync_end - ml.vsync_start, 8)
                self.assertEqual(ml.vtotal - ml.vsync_end, 6)
                self.assertGreater(ml.vsync_start, ml.vdisplay)
                self.assertAlmostEqual(ml.actual_refresh, r, delta=0.01)
                # clock = int(refresh * vtotal * htotal / 1000)
                self.assertEqual(
                    ml.clock_khz,
                    int(r * ml.vtotal * ml.htotal / 1000.0))


class ErrorTests(unittest.TestCase):
    def test_refresh_too_high_raises(self):
        for fn in (timings.cvt, timings.cvt_rb, timings.cvt_rb2,
                   timings.gtf):
            with self.subTest(fn=fn.__name__):
                with self.assertRaises((ValueError, timings.TimingError)):
                    fn(3840, 2160, 5000)

    def test_invalid_dimensions_and_refresh(self):
        for args in [(0, 480, 60), (640, -1, 60), (640, 480, 0),
                     (640, 480, -60), (8, 8, 60), (40000, 100, 60)]:
            with self.assertRaises((ValueError, timings.TimingError)):
                timings.calc(*args, "cvt-rb2")

    def test_high_but_valid_refresh_works_with_rb2(self):
        # RBv2 is the standard that copes with very high refresh rates.
        ml = timings.cvt_rb2(1920, 1080, 500)
        self.assertGreater(ml.clock_khz, 0)
        self.assertAlmostEqual(ml.refresh, 500, delta=0.5)

    def test_calc_dispatch(self):
        self.assertEqual(timings.calc(1920, 1080, 60, "cvt").clock_khz, 173000)
        self.assertEqual(timings.calc(1920, 1080, 60, "cvt-rb").clock_khz,
                         138500)
        self.assertEqual(timings.calc(1920, 1080, 60, "gtf").clock_khz, 172800)
        self.assertEqual(timings.calc(1920, 1080, 60, "cvt-rb2").clock_khz,
                         133320)
        self.assertEqual(set(timings.STANDARDS),
                         {"cvt", "cvt-rb", "cvt-rb2", "gtf"})
        with self.assertRaises(ValueError):
            timings.calc(1920, 1080, 60, "nonsense")

    def test_default_standard_is_cvt_rb2(self):
        self.assertEqual(timings.calc(1920, 1080, 60),
                         timings.cvt_rb2(1920, 1080, 60))


class ParsingTests(unittest.TestCase):
    def test_roundtrip_all_standards(self):
        for standard in timings.STANDARDS:
            with self.subTest(standard=standard):
                ml = timings.calc(2560, 1440, 120, standard)
                back = timings.parse_modeline(ml.timing_string())
                self.assertEqual(_values(back), _values(ml))
                self.assertEqual(back.clock_khz, ml.clock_khz)
                self.assertEqual(back.hsync_positive, ml.hsync_positive)
                self.assertEqual(back.vsync_positive, ml.vsync_positive)

    def test_accepts_modeline_prefix_and_name(self):
        p = timings.parse_modeline(
            'Modeline "x" 746.064 2560 2568 2600 2640 1440 1556 1564 1570 '
            '+hsync -vsync')
        self.assertEqual(p.hdisplay, 2560)
        self.assertEqual(p.clock_khz, 746064)
        self.assertTrue(p.hsync_positive)
        self.assertFalse(p.vsync_positive)
        self.assertAlmostEqual(p.refresh, 180, delta=0.1)
        q = timings.parse_modeline(
            '  "2560x1440_180.00" 746.064 2560 2568 2600 2640 1440 1556 1564 '
            '1570 +hsync -vsync ')
        self.assertEqual(p, q)

    def test_xorg_modeline_and_xrandr_args(self):
        ml = timings.calc(1920, 1080, 60, "cvt-rb2")
        self.assertEqual(
            ml.xorg_modeline("1920x1080_60"),
            'Modeline "1920x1080_60" 133.32 1920 1928 1960 2000 1080 1097 '
            '1105 1111 +hsync -vsync')
        self.assertEqual(ml.xrandr_args()[0], "133.32")
        self.assertEqual(len(ml.xrandr_args()), 11)
        # 3-decimal clocks when the clock is not a multiple of 10 kHz
        ml2 = timings.cvt_rb2(3840, 2160, 144)
        self.assertTrue(ml2.timing_string().startswith("1306.206 "))

    def test_rejects_bad_modelines(self):
        bad = [
            "", "junk", "100 1 2 3",
            "746 2560 2568 2600 2640 1440 1556 1564 1440",
            "0 1920 1928 1960 2000 1080 1097 1105 1111 +hsync -vsync",
            "-5 1920 1928 1960 2000 1080 1097 1105 1111 +hsync -vsync",
            "abc 1920 1928 1960 2000 1080 1097 1105 1111",
            "133.32 1920.5 1928 1960 2000 1080 1097 1105 1111",
            "133.32 1920 1900 1960 2000 1080 1097 1105 1111",
            "133.32 1920 1928 1960 2000 1080 1105 1097 1111",
        ]
        for text in bad:
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    timings.parse_modeline(text)

    def test_flags_are_optional_and_default_negative(self):
        ml = timings.parse_modeline(
            "133.32 1920 1928 1960 2000 1080 1097 1105 1111")
        self.assertEqual(ml.flags, "-hsync -vsync")

    def test_matching_standard_finds_the_formula(self):
        for standard in timings.STANDARDS:
            for w, h, r in [(1920, 1080, 60), (2560, 1440, 75),
                            (1366, 768, 60)]:
                ml = timings.calc(w, h, r, standard)
                match = timings.matching_standard(ml)
                self.assertIsNotNone(match, f"{standard} {w}x{h}@{r}")
                self.assertEqual(match[0], standard,
                                 f"{w}x{h}@{r} matched {match}")

    def test_matching_standard_rejects_nonsense(self):
        ml = timings.parse_modeline(
            "123.456 1920 1930 1961 2000 1080 1081 1082 1111 +hsync +vsync")
        self.assertIsNone(timings.matching_standard(ml))

    def test_describe_and_mode_name(self):
        ml = timings.calc(1920, 1080, 59.94, "cvt-rb2")
        text = timings.describe_timing(ml)
        self.assertIn("1920x1080", text)
        self.assertIn("MHz", text)
        self.assertEqual(timings.mode_name(1920, 1080, 60), "1920x1080_60")
        self.assertEqual(timings.mode_name(1920, 1080, 59.94), "1920x1080_59.94")


class LibxcvtTests(unittest.TestCase):
    """Differential check of CVT and CVT-RB against libxcvt."""

    SIZES = [(640, 480), (640, 360), (800, 600), (1024, 768), (1152, 864),
             (1280, 720), (1280, 800), (1280, 1024), (1360, 768),
             (1366, 768), (1400, 1050), (1440, 900), (1600, 900),
             (1600, 1200), (1680, 1050), (1920, 1080), (1920, 1200),
             (2048, 1152), (2560, 1080), (2560, 1440), (2560, 1600),
             (3440, 1440), (3840, 2160), (4096, 2160)]
    RATES = [23.976, 24, 25, 29.97, 30, 48, 50, 59.94, 60, 70, 72, 75, 85,
             90, 100, 120, 144, 165, 180, 200, 240, 360]

    def test_cvt_and_cvt_rb_match_libxcvt(self):
        lib = _load_xcvt()
        if lib is None:
            self.skipTest("libxcvt is not installed")
        # 0.1.2 and earlier place the CVT horizontal sync start one 8-pixel
        # step later than 0.1.3; ModeLab follows the corrected 0.1.3 output.
        probe = lib.libxcvt_gen_mode_info(640, 480, 60, False, False)
        if probe and probe.contents.hsync_start == 664:
            self.skipTest("system libxcvt predates 0.1.3 CVT sync rounding")
        for reduced, fn in ((False, timings.cvt), (True, timings.cvt_rb)):
            label = "CVT-RB" if reduced else "CVT"
            for w, h in self.SIZES:
                for r in self.RATES:
                    with self.subTest(standard=label, w=w, h=h, r=r):
                        ptr = lib.libxcvt_gen_mode_info(w, h, r, reduced,
                                                        False)
                        if not ptr:
                            # libxcvt rejects the request; ours should too.
                            with self.assertRaises(
                                    (ValueError, timings.TimingError)):
                                fn(w, h, r)
                            continue
                        info = ptr.contents
                        expected = (
                            info.dot_clock, info.hdisplay, info.hsync_start,
                            info.hsync_end, info.htotal, info.vdisplay,
                            info.vsync_start, info.vsync_end, info.vtotal,
                            bool(info.mode_flags & 0x1),
                            bool(info.mode_flags & 0x4))
                        ml = fn(w, h, r)
                        got = (ml.clock_khz, *_values(ml),
                               ml.hsync_positive, ml.vsync_positive)
                        self.assertEqual(got, expected)


if __name__ == "__main__":
    unittest.main()
