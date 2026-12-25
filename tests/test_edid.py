"""EDID engine tests.

The self-contained tests build small synthetic EDIDs.  Tests marked
"real" optionally use the EDID of an actually connected display and are
skipped when none is available.
"""

import glob
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from modelab import edid, timings
from modelab.edid import BASE_DESCRIPTOR_OFFSETS, HEADER, Edid, EdidError


def text_descriptor(tag: int, text: str) -> bytes:
    d = bytearray(18)
    d[3] = tag
    raw = text.encode("ascii")
    d[5:5 + len(raw)] = raw
    if len(raw) < 13:
        d[5 + len(raw)] = 0x0A
    return bytes(d)


def range_descriptor(vmin=48, vmax=144, hmin=30, hmax=160, max_clock=60,
                     flags=0) -> bytes:
    d = bytearray(18)
    d[3] = 0xFD
    d[4] = flags
    d[5], d[6], d[7], d[8] = vmin, vmax, hmin, hmax
    d[9] = max_clock
    d[10] = 0x00
    return bytes(d)


def make_base_edid(width_cm=52, height_cm=29, version=(1, 4)) -> Edid:
    """Minimal valid base block with four dummy descriptor slots."""
    b = bytearray(128)
    b[0:8] = HEADER
    b[8:10] = (0x04, 0x69)        # manufacturer "ACI"
    b[10], b[11] = 0x34, 0x12     # product code 0x1234
    b[12:16] = (0x78, 0x56, 0x34, 0x12)
    b[16] = 12
    b[17] = 33                    # 2023
    b[18], b[19] = version
    b[20] = 0xA5
    b[21], b[22] = width_cm, height_cm
    b[35:37] = (0x01, 0x01)
    for off in BASE_DESCRIPTOR_OFFSETS:
        b[off + 3] = 0x10         # dummy descriptor
    e = Edid(bytes(b))
    e.fix_checksums()
    return e


def _first_real_edid():
    for path in sorted(glob.glob("/sys/class/drm/card*-*/edid")):
        try:
            with open(path, "rb") as f:
                data = f.read()
            if len(data) >= 128:
                conn = os.path.basename(os.path.dirname(path))
                return conn, data
        except OSError:
            pass
    return None, None


class BaseEdidTests(unittest.TestCase):
    def test_minimal_edid_is_valid(self):
        e = make_base_edid()
        self.assertEqual(e.block_count, 1)
        self.assertEqual(e.checksum_errors(), [])
        self.assertEqual(e.extension_tag(0), 0x00)

    def test_monitor_info_decodes_identity_and_size(self):
        info = make_base_edid().monitor_info()
        self.assertEqual(info.manufacturer, "ACI")
        self.assertEqual(info.product_code, 0x1234)
        self.assertEqual(info.serial_number, 0x12345678)
        self.assertEqual(info.week, 12)
        self.assertEqual(info.year, 2023)
        self.assertEqual(info.edid_version, "1.4")
        self.assertEqual((info.width_cm, info.height_cm), (52, 29))
        self.assertAlmostEqual(info.diagonal_inches, 23.0, delta=0.5)
        self.assertEqual(info.display_name, "ACI 1234")
        self.assertIn("ACI", info.summary())

    def test_name_serial_and_range_limit_descriptors(self):
        e = make_base_edid()
        e.data[54:72] = text_descriptor(0xFC, "Test Panel 27")
        e.data[72:90] = text_descriptor(0xFF, "SN-0042")
        e.data[90:108] = range_descriptor(vmin=48, vmax=144, hmin=30,
                                          hmax=160, max_clock=60)
        e.fix_checksums()
        info = e.monitor_info()
        self.assertEqual(info.name, "Test Panel 27")
        self.assertEqual(info.serial_text, "SN-0042")
        self.assertEqual(info.display_name, "Test Panel 27")
        self.assertEqual((info.min_vrefresh, info.max_vrefresh), (48, 144))
        self.assertEqual((info.min_hsync_khz, info.max_hsync_khz), (30, 160))
        self.assertEqual(info.max_pixel_clock_mhz, 600)

    def test_range_limit_offsets_on_edid_1_4(self):
        e = make_base_edid()
        # EDID 1.4 offset flags: bit 0 min V, bit 1 max V, bit 2 min H,
        # bit 3 max H; each set bit adds 255 to that limit.  Raise both
        # maxima here.
        e.data[90:108] = range_descriptor(vmin=48, vmax=48, hmin=30,
                                          hmax=30, max_clock=30, flags=0x0A)
        e.fix_checksums()
        info = e.monitor_info()
        self.assertEqual(info.max_vrefresh, 303)
        self.assertEqual(info.max_hsync_khz, 285)
        self.assertEqual(info.min_vrefresh, 48)
        self.assertEqual(info.min_hsync_khz, 30)

    def test_checksum_errors_detected_and_repaired(self):
        e = make_base_edid()
        e.data[20] ^= 0x55
        self.assertEqual(e.checksum_errors(), [0])
        fixed = Edid(e.to_bytes())
        self.assertEqual(fixed.checksum_errors(), [])

    def test_invalid_edids_rejected(self):
        with self.assertRaises(EdidError):
            Edid(b"\x00" * 100)
        with self.assertRaises(EdidError):
            Edid(b"\x01" * 128)
        with self.assertRaises(EdidError):
            Edid(b"")
        with self.assertRaises(EdidError):
            Edid(HEADER + b"\x00" * 100)        # header but wrong length

    def test_loading_from_file_and_connector(self):
        e = make_base_edid()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "edid.bin")
            with open(path, "wb") as f:
                f.write(e.to_bytes())
            self.assertEqual(Edid.from_file(path).block_count, 1)
            empty = os.path.join(td, "empty.bin")
            open(empty, "wb").close()
            with self.assertRaises(EdidError):
                Edid.from_file(empty)
            with self.assertRaises(EdidError):
                Edid.from_file(os.path.join(td, "missing.bin"))

            # from_connector expects <sysfs>/<cardN-CONN>/edid
            card = os.path.join(td, "card0-DP-1")
            os.makedirs(card)
            with open(os.path.join(card, "edid"), "wb") as f:
                f.write(e.to_bytes())
            loaded = Edid.from_connector("card0-DP-1", sysfs=td)
            self.assertEqual(loaded.monitor_info().manufacturer, "ACI")
            os.makedirs(os.path.join(td, "card0-DP-2"))
            with self.assertRaises(EdidError):
                Edid.from_connector("card0-DP-2", sysfs=td)

    def test_physical_size_mm(self):
        self.assertEqual(make_base_edid(70, 39).physical_size_mm(), (700, 390))


class DtdTests(unittest.TestCase):
    def test_dtd_roundtrip(self):
        for standard in timings.STANDARDS:
            ml = timings.calc(1920, 1080, 75, standard)
            dtd = Edid.encode_dtd(ml, 700, 390)
            self.assertEqual(len(dtd), 18)
            decoded = Edid.decode_dtd(dtd)
            self.assertIsNotNone(decoded)
            self.assertEqual((decoded.width, decoded.height), (1920, 1080))
            self.assertEqual(decoded.pixel_clock_khz, ml.clock_khz)
            self.assertAlmostEqual(decoded.refresh, ml.refresh, delta=0.05)
            # image size in millimetres survives the 12-bit packing
            w = dtd[12] | ((dtd[14] & 0xF0) << 4)
            h = dtd[13] | ((dtd[14] & 0x0F) << 8)
            self.assertEqual((w, h), (700, 390))
            # sync polarity bits
            self.assertEqual(bool(dtd[17] & 0x02), ml.hsync_positive)
            self.assertEqual(bool(dtd[17] & 0x04), ml.vsync_positive)

    def test_dtd_without_physical_size_uses_pixel_derived_size(self):
        ml = timings.calc(1920, 1080, 60, "cvt-rb2")
        dtd = Edid.encode_dtd(ml)
        w = dtd[12] | ((dtd[14] & 0xF0) << 4)
        h = dtd[13] | ((dtd[14] & 0x0F) << 8)
        self.assertEqual((w, h), (480, 270))

    def test_dtd_rejects_values_that_do_not_fit(self):
        fast = timings.calc(3840, 2160, 144, "cvt-rb2")
        with self.assertRaises(EdidError):
            Edid.encode_dtd(fast)
        too_wide = timings.calc(5120, 1440, 60, "cvt")
        with self.assertRaises(EdidError):
            Edid.encode_dtd(too_wide)

    def test_decode_ignores_non_timing_descriptors(self):
        self.assertIsNone(Edid.decode_dtd(bytes(18)))
        self.assertIsNone(Edid.decode_dtd(range_descriptor()))


class DisplayIdTests(unittest.TestCase):
    def test_type1_roundtrip_and_fields(self):
        cases = [(1920, 1080, 60), (2560, 1440, 144), (2560, 1080, 75),
                 (1000, 700, 60), (1600, 900, 120), (640, 480, 61)]
        for w, h, r in cases:
            with self.subTest(w=w, h=h, r=r):
                ml = timings.calc(w, h, r, "cvt-rb2")
                rec = Edid.encode_type1(ml)
                self.assertEqual(len(rec), 20)
                decoded = Edid.decode_type1(rec)
                self.assertIsNotNone(decoded)
                self.assertEqual((decoded.width, decoded.height), (w, h))
                self.assertAlmostEqual(decoded.refresh, ml.refresh,
                                       delta=0.1)
                self.assertLessEqual(
                    abs(decoded.pixel_clock_khz - ml.clock_khz), 10)

    def test_preferred_and_sync_polarity_flags(self):
        ml = timings.calc(1920, 1080, 60, "cvt-rb2")
        rec = Edid.encode_type1(ml)
        hfront = (rec[8] | (rec[9] << 8))
        vfront = (rec[16] | (rec[17] << 8))
        self.assertEqual(bool(hfront & 0x8000), ml.hsync_positive)
        self.assertEqual(bool(vfront & 0x8000), ml.vsync_positive)
        # 16:9 aspect code is 4
        self.assertEqual(rec[3] & 0x0F, 4)
        self.assertEqual(Edid.encode_type1(
            timings.calc(2560, 1080, 60, "cvt-rb2"))[3] & 0x0F, 6)  # 64:27
        self.assertEqual(Edid.encode_type1(
            timings.calc(1000, 700, 60, "cvt-rb2"))[3] & 0x0F, 8)

    def test_decode_rejects_short_record(self):
        self.assertIsNone(Edid.decode_type1(b"\x00" * 19))


class AddModeTests(unittest.TestCase):
    def test_add_mode_uses_free_base_dtd_slot(self):
        e = make_base_edid()
        ml = timings.calc(1920, 1080, 75, "cvt-rb2")
        self.assertEqual(e.add_mode(ml), "base-dtd")
        data = e.to_bytes()
        self.assertEqual(data[126], 0)
        re = Edid(data)
        self.assertEqual(re.checksum_errors(), [])
        modes = re.modes()
        self.assertEqual(len(modes), 1)
        self.assertEqual(modes[0].location, "base-dtd")
        self.assertEqual((modes[0].width, modes[0].height), (1920, 1080))
        self.assertAlmostEqual(modes[0].refresh, 75, delta=0.05)
        # The new DTD carries the panel size from the base block.
        self.assertEqual(data[54:72], Edid.encode_dtd(ml, 520, 290))

    def test_find_mode_after_adding(self):
        e = make_base_edid()
        ml = timings.calc(1920, 1080, 75, "cvt-rb2")
        self.assertIsNone(e.find_mode(ml))
        e.add_mode(ml)
        found = e.find_mode(ml)
        self.assertIsNotNone(found)
        self.assertEqual((found.width, found.height), (1920, 1080))

    def test_add_mode_falls_back_to_displayid_for_large_timings(self):
        e = make_base_edid()
        ml = timings.calc(3840, 2160, 144, "cvt-rb2")
        self.assertFalse(e.fits_dtd(ml))
        self.assertEqual(e.add_mode(ml), "displayid")
        self.assertEqual(e.block_count, 2)
        data = e.to_bytes()
        self.assertEqual(data[126], 1)          # extension count
        re = Edid(data)
        self.assertEqual(re.checksum_errors(), [])
        self.assertEqual(re.extension_tag(1), edid.DISPLAYID_TAG)
        modes = re.modes()
        self.assertEqual(len(modes), 1)
        self.assertEqual(modes[0].location, "displayid")
        self.assertEqual((modes[0].width, modes[0].height), (3840, 2160))
        self.assertAlmostEqual(modes[0].refresh, 144, delta=0.05)
        # DisplayID section checksum covers bytes 1..(5+size).
        start = 128
        size = data[start + 2]
        self.assertEqual(sum(data[start + 1:start + 5 + size + 1]) & 0xFF, 0)

    def test_overflow_to_second_displayid_extension(self):
        e = make_base_edid()
        # Fill the four base slots with timings that fit a DTD.
        for r in (60, 75, 100, 120):
            self.assertEqual(e.add_mode(timings.calc(1920, 1080, r,
                                                     "cvt-rb2")), "base-dtd")
        # Then push oversized timings into DisplayID extensions.
        big_rates = [240 - i for i in range(5)]   # clocks all > 655 MHz
        placements = []
        for r in big_rates:
            placements.append(e.add_mode(timings.calc(2560, 1440, r,
                                                      "cvt-rb2")))
        # 5 records fit one block: 3-byte block header + 5*20 = 103 <= 121
        self.assertEqual(placements, ["displayid"] * 5)
        self.assertEqual(e.block_count, 2)
        # The sixth record forces a second DisplayID extension block.
        self.assertEqual(e.add_mode(timings.calc(2560, 1440, 235,
                                                 "cvt-rb2")), "displayid")
        self.assertEqual(e.block_count, 3)
        data = e.to_bytes()
        self.assertEqual(data[126], 2)
        re = Edid(data)
        self.assertEqual(re.checksum_errors(), [])
        self.assertEqual(re.extension_tag(1), edid.DISPLAYID_TAG)
        self.assertEqual(re.extension_tag(2), edid.DISPLAYID_TAG)
        modes = re.modes()
        self.assertEqual(len(modes), 10)
        self.assertEqual(sum(1 for m in modes if m.location == "displayid"), 6)
        sections = [m for m in modes if m.location == "displayid"]
        self.assertEqual([round(m.refresh) for m in sections],
                         [240, 239, 238, 237, 236, 235])

    def test_edid_full_raises_instead_of_corrupting(self):
        e = make_base_edid()
        for r in (60, 75, 100, 120):
            e.add_mode(timings.calc(1920, 1080, r, "cvt-rb2"))
        added = 0
        try:
            for r in range(240, 100, -1):
                e.add_mode(timings.calc(2560, 1440, r, "cvt-rb2"))
                added += 1
        except EdidError as exc:
            self.assertIn("full", str(exc).lower())
        else:
            self.fail("expected EdidError once the EDID was full")
        self.assertEqual(e.block_count, 4)       # base + 3 extensions
        self.assertEqual(added, 15)              # 3 extensions x 5 records
        re = Edid(e.to_bytes())
        self.assertEqual(re.checksum_errors(), [])
        self.assertEqual(len(re.modes()), 4 + 15)

    def test_cta_extension_dtd_area_is_used_when_base_is_full(self):
        e = make_base_edid()
        for r in (60, 75, 100, 120):
            e.add_mode(timings.calc(1920, 1080, r, "cvt-rb2"))
        ext = bytearray(128)
        ext[0] = edid.CTA_TAG
        ext[1] = 0x03
        ext[2] = 4              # DTDs start right after the 4-byte header
        e.data.extend(ext)
        e.data[126] = 1
        e.fix_checksums()
        self.assertEqual(e.add_mode(timings.calc(1920, 1080, 144,
                                                 "cvt-rb2")), "cta-dtd")
        re = Edid(e.to_bytes())
        self.assertEqual(re.checksum_errors(), [])
        cta_modes = [m for m in re.modes() if m.location == "cta-dtd"]
        self.assertEqual(len(cta_modes), 1)
        self.assertAlmostEqual(cta_modes[0].refresh, 144, delta=0.05)
        # A second one goes into the next free CTA DTD slot.
        self.assertEqual(e.add_mode(timings.calc(1600, 900, 90, "cvt-rb2")),
                         "cta-dtd")

    def test_existing_displayid_extension_is_extended(self):
        e = make_base_edid()
        ext = bytearray(128)
        ext[0] = edid.DISPLAYID_TAG
        ext[1] = 0x12
        payload = bytes((edid.TYPE1_TAG, 0x00, 20)) + \
            Edid.encode_type1(timings.calc(1920, 1080, 60, "cvt-rb2"))
        ext[2] = len(payload)
        ext[5:5 + len(payload)] = payload
        e.data.extend(ext)
        e.data[126] = 1
        e.fix_checksums()
        before = e.block_count
        self.assertEqual(e.add_mode(timings.calc(3840, 2160, 120,
                                                 "cvt-rb2")), "displayid")
        self.assertEqual(e.block_count, before)     # extended, not appended
        re = Edid(e.to_bytes())
        self.assertEqual(re.checksum_errors(), [])
        self.assertEqual(len(re.modes()), 2)

    def test_placement_description(self):
        self.assertIn("base block", edid.describe_placement("base-dtd"))
        self.assertIn("CTA", edid.describe_placement("cta-dtd"))
        self.assertIn("DisplayID", edid.describe_placement("displayid"))


class RealEdidTests(unittest.TestCase):
    """Tests against the EDID of a connected display (skipped if none)."""

    def setUp(self):
        self.connector, self.raw = _first_real_edid()
        if self.raw is None:
            self.skipTest("no connected display with an EDID")

    def test_real_edid_parses_and_keeps_its_checksums(self):
        e = Edid.from_connector(self.connector)
        info = e.monitor_info()
        self.assertEqual(len(info.edid_version), 3)
        data = e.to_bytes()
        self.assertEqual(Edid(data).checksum_errors(), [])
        self.assertEqual(len(data), len(e.data))

    def test_real_edid_accepts_a_custom_mode_without_touching_other_bytes(self):
        e = Edid.from_connector(self.connector)
        original = bytes(e.data)
        ml = timings.calc(1920, 1080, 75, "cvt-rb2")
        placement = e.add_mode(ml)
        self.assertIn(placement, ("base-dtd", "cta-dtd", "displayid"))
        data = e.to_bytes()
        re = Edid(data)
        self.assertEqual(re.checksum_errors(), [])
        found = re.find_mode(ml)
        self.assertIsNotNone(found)
        self.assertEqual(found.location, placement)
        # Bytes outside the chosen target area are preserved (except
        # checksums and possibly the extension count), so every timing
        # the display originally declared is still there.
        if placement == "displayid":
            self.assertEqual(data[:128][:126], original[:128][:126])
        before = {(m.width, m.height, m.pixel_clock_khz, m.location)
                  for m in Edid(original).modes()}
        after = {(m.width, m.height, m.pixel_clock_khz, m.location)
                 for m in re.modes()}
        self.assertTrue(before <= after, f"lost modes: {before - after}")


if __name__ == "__main__":
    unittest.main()
