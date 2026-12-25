"""EDID reading, parsing and patching.

A monitor's EDID is a small binary blob (one or more 128-byte blocks)
that tells the graphics driver which timings the display supports.  This
module can decode what a display declares and add a custom timing to a
copy of the EDID, in the same places Windows CRU puts them:

* an 18-byte Detailed Timing Descriptor (DTD) in a free slot of the base
  block, or in the DTD area of a CTA-861 extension, when the timing fits
  the DTD field widths;
* otherwise (or when those areas are full) a 20-byte DisplayID Type I
  timing record inside a DisplayID extension, which is created when the
  EDID has none.

Every byte that was already present is preserved; only checksums are
recomputed when saving.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import timings
from .timings import Modeline

BLOCK_SIZE = 128
HEADER = bytes((0x00, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0xFF, 0x00))
BASE_DESCRIPTOR_OFFSETS = (54, 72, 90, 108)

CTA_TAG = 0x02
DISPLAYID_TAG = 0x70
TYPE1_TAG = 0x03
DISPLAYID_MAX_PAYLOAD = 121          # 128 - 5 header - 2 checksums
MAX_BLOCKS = 4                       # base block + up to 3 extensions

# DTD field limits
DTD_MAX_CLOCK_10KHZ = 0xFFFF         # 655.35 MHz
DTD_MAX_ACTIVE = 0xFFF               # 12 bits
DTD_MAX_BLANK = 0xFFF
DTD_MAX_HFRONT = 0x3FF
DTD_MAX_HSYNC = 0x3FF
DTD_MAX_VFRONT = 0x3F
DTD_MAX_VSYNC = 0x3F
DTD_MAX_IMAGE_MM = 0xFFF

LINE_PIXELS = 0x8000                 # DisplayID Type I "preferred" flag


class EdidError(ValueError):
    """The EDID is invalid, or the requested mode cannot be added to it."""


@dataclass(frozen=True)
class EdidMode:
    """A timing carried by an EDID."""

    width: int
    height: int
    refresh: float
    pixel_clock_khz: int
    location: str = ""              # base-dtd / cta-dtd / displayid

    def label(self) -> str:
        return f"{self.width}x{self.height} @ {self.refresh:.2f} Hz"


@dataclass(frozen=True)
class MonitorInfo:
    """Identity and declared limits of a display."""

    manufacturer: str = ""
    product_code: int = 0
    serial_number: int = 0
    week: int = 0
    year: int = 0
    edid_version: str = ""
    name: str = ""
    serial_text: str = ""
    width_cm: int = 0
    height_cm: int = 0
    min_vrefresh: int = 0
    max_vrefresh: int = 0
    min_hsync_khz: int = 0
    max_hsync_khz: int = 0
    max_pixel_clock_mhz: int = 0

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.manufacturer:
            return f"{self.manufacturer} {self.product_code:04X}"
        return "unknown display"

    @property
    def diagonal_inches(self) -> float:
        if not (self.width_cm and self.height_cm):
            return 0.0
        return ((self.width_cm ** 2 + self.height_cm ** 2) ** 0.5) / 2.54

    def summary(self) -> str:
        parts = [self.display_name]
        if self.width_cm and self.height_cm:
            parts.append(f"{self.width_cm}x{self.height_cm} cm "
                         f"({self.diagonal_inches:.0f} in)")
        if self.year:
            made = f"made {self.year}"
            if self.week:
                made += f" week {self.week}"
            parts.append(made)
        if self.max_vrefresh:
            limit = f"{self.min_vrefresh}-{self.max_vrefresh} Hz"
            if self.max_hsync_khz:
                limit += f", {self.min_hsync_khz}-{self.max_hsync_khz} kHz"
            if self.max_pixel_clock_mhz:
                limit += f", up to {self.max_pixel_clock_mhz} MHz pixel clock"
            parts.append("declared limits: " + limit)
        return "   ".join(parts)


def _type1_aspect(width: int, height: int) -> int:
    """DisplayID Type I aspect-ratio code (flag bits 0-3)."""
    ratios = ((1, 1), (5, 4), (4, 3), (15, 9), (16, 9), (16, 10),
              (64, 27), (256, 135))
    for code, (a, b) in enumerate(ratios):
        if width * b == height * a:
            return code
    return 8  # undefined / other


class Edid:
    """A parsed EDID that can be inspected and patched in memory."""

    def __init__(self, data: bytes | bytearray):
        data = bytes(data)
        if len(data) < BLOCK_SIZE or len(data) % BLOCK_SIZE != 0:
            raise EdidError(
                f"EDID length {len(data)} is not a non-zero multiple of 128")
        if data[:8] != HEADER:
            raise EdidError("not an EDID: bad header")
        self.data = bytearray(data)

    # -- loading -----------------------------------------------------------

    @classmethod
    def from_file(cls, path: str) -> "Edid":
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            raise EdidError(f"cannot read {path}: {exc}") from exc
        if not raw:
            raise EdidError(f"{path} is empty (display disconnected?)")
        return cls(raw)

    @classmethod
    def from_connector(cls, drm_name: str, sysfs: str = "/sys/class/drm") -> "Edid":
        """Load the EDID of a DRM connector such as ``card1-DP-1``."""
        path = os.path.join(sysfs, drm_name, "edid")
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            raise EdidError(f"cannot read the EDID of {drm_name}: {exc}") from exc
        if not raw:
            raise EdidError(f"{drm_name} has no EDID (display disconnected?)")
        return cls(raw)

    # -- blocks and checksums ------------------------------------------------

    @property
    def block_count(self) -> int:
        return len(self.data) // BLOCK_SIZE

    def block(self, index: int) -> bytes:
        start = index * BLOCK_SIZE
        return bytes(self.data[start:start + BLOCK_SIZE])

    def extension_tag(self, index: int) -> int:
        return self.data[index * BLOCK_SIZE]

    def _find_extension(self, tag: int) -> int | None:
        for i in range(1, self.block_count):
            if self.extension_tag(i) == tag:
                return i
        return None

    def _fix_displayid_section_checksum(self, index: int) -> None:
        start = index * BLOCK_SIZE
        size = min(self.data[start + 2], DISPLAYID_MAX_PAYLOAD)
        pos = start + 5 + size
        if pos >= start + BLOCK_SIZE - 1:
            return
        self.data[pos] = 0
        self.data[pos] = (-sum(self.data[start + 1:pos])) & 0xFF

    def fix_checksums(self) -> None:
        for i in range(self.block_count):
            start = i * BLOCK_SIZE
            self.data[start + 127] = (-sum(self.data[start:start + 127])) & 0xFF
            if i > 0 and self.data[start] == DISPLAYID_TAG:
                self._fix_displayid_section_checksum(i)

    def checksum_errors(self) -> list[int]:
        bad = []
        for i in range(self.block_count):
            start = i * BLOCK_SIZE
            if sum(self.data[start:start + BLOCK_SIZE]) & 0xFF:
                bad.append(i)
        return bad

    def to_bytes(self) -> bytes:
        self.fix_checksums()
        return bytes(self.data)

    # -- DTD encode / decode -------------------------------------------------

    @staticmethod
    def encode_dtd(ml: Modeline, width_mm: int = 0, height_mm: int = 0) -> bytes:
        pclk = (ml.clock_khz + 5) // 10      # round half up to 10 kHz units
        h_front = ml.hsync_start - ml.hdisplay
        h_sync = ml.hsync_end - ml.hsync_start
        h_blank = ml.htotal - ml.hdisplay
        v_front = ml.vsync_start - ml.vdisplay
        v_sync = ml.vsync_end - ml.vsync_start
        v_blank = ml.vtotal - ml.vdisplay

        if pclk > DTD_MAX_CLOCK_10KHZ:
            raise EdidError("pixel clock is over 655.35 MHz and does not fit a DTD")
        if ml.hdisplay > DTD_MAX_ACTIVE or ml.vdisplay > DTD_MAX_ACTIVE \
                or h_blank > DTD_MAX_BLANK or v_blank > DTD_MAX_BLANK \
                or h_front > DTD_MAX_HFRONT or h_sync > DTD_MAX_HSYNC \
                or v_front > DTD_MAX_VFRONT or v_sync > DTD_MAX_VSYNC \
                or h_front < 0 or v_front < 0 or h_sync <= 0 or v_sync <= 0:
            raise EdidError("timing values do not fit the DTD field limits")

        # Bytes 12-14 describe the visible picture size in millimetres.
        # Displays use it for DPI and scaling, so keep the real panel size
        # from the base block when it is known; only fall back to the
        # pixel-derived value for EDIDs that do not state their size.
        img_w = width_mm if 0 < width_mm <= DTD_MAX_IMAGE_MM \
            else min(ml.hdisplay // 4, DTD_MAX_IMAGE_MM)
        img_h = height_mm if 0 < height_mm <= DTD_MAX_IMAGE_MM \
            else min(ml.vdisplay // 4, DTD_MAX_IMAGE_MM)
        if img_w <= 0:
            img_w = min(ml.hdisplay // 4, DTD_MAX_IMAGE_MM)
        if img_h <= 0:
            img_h = min(ml.vdisplay // 4, DTD_MAX_IMAGE_MM)

        d = bytearray(18)
        d[0] = pclk & 0xFF
        d[1] = (pclk >> 8) & 0xFF
        d[2] = ml.hdisplay & 0xFF
        d[3] = h_blank & 0xFF
        d[4] = ((ml.hdisplay & 0xF00) >> 4) | ((h_blank & 0xF00) >> 8)
        d[5] = ml.vdisplay & 0xFF
        d[6] = v_blank & 0xFF
        d[7] = ((ml.vdisplay & 0xF00) >> 4) | ((v_blank & 0xF00) >> 8)
        d[8] = h_front & 0xFF
        d[9] = h_sync & 0xFF
        d[10] = ((v_front & 0x0F) << 4) | (v_sync & 0x0F)
        d[11] = (((h_front & 0x300) >> 2) | ((h_sync & 0x300) >> 4)
                 | ((v_front & 0x30) >> 2) | ((v_sync & 0x30) >> 4))
        d[12] = img_w & 0xFF
        d[13] = img_h & 0xFF
        d[14] = ((img_w & 0xF00) >> 4) | ((img_h & 0xF00) >> 8)
        # Bytes 15-16 are the borders, which stay zero.
        d[17] = 0x18                     # digital separate sync, no interlace
        if ml.hsync_positive:
            d[17] |= 0x02
        if ml.vsync_positive:
            d[17] |= 0x04
        return bytes(d)

    @staticmethod
    def decode_dtd(d: bytes) -> EdidMode | None:
        """Decode an 18-byte DTD; None if the slot is not a timing."""
        if len(d) < 18 or (d[0] == 0 and d[1] == 0):
            return None
        pclk_khz = (d[0] | (d[1] << 8)) * 10
        hactive = d[2] | ((d[4] & 0xF0) << 4)
        hblank = d[3] | ((d[4] & 0x0F) << 8)
        vactive = d[5] | ((d[7] & 0xF0) << 4)
        vblank = d[6] | ((d[7] & 0x0F) << 8)
        if hactive <= 0 or vactive <= 0:
            return None
        htotal = hactive + hblank
        vtotal = vactive + vblank
        if htotal <= 0 or vtotal <= 0 or pclk_khz <= 0:
            return None
        interlaced = bool(d[17] & 0x80)
        refresh = pclk_khz * 1000.0 / (htotal * vtotal)
        if interlaced:
            vactive *= 2
            refresh *= 2
        return EdidMode(width=hactive, height=vactive, refresh=refresh,
                        pixel_clock_khz=pclk_khz)

    # -- DisplayID Type I encode / decode --------------------------------------

    @staticmethod
    def encode_type1(ml: Modeline) -> bytes:
        h_front = ml.hsync_start - ml.hdisplay
        h_sync = ml.hsync_end - ml.hsync_start
        h_blank = ml.htotal - ml.hdisplay
        v_front = ml.vsync_start - ml.vdisplay
        v_sync = ml.vsync_end - ml.vsync_start
        v_blank = ml.vtotal - ml.vdisplay
        if min(h_front, h_sync, h_blank, v_front, v_sync, v_blank) < 1:
            raise EdidError("blanking/sync values must be at least 1 for DisplayID")
        max16 = 0xFFFF
        if max(ml.hdisplay, ml.vdisplay, h_blank, v_blank, h_sync, v_sync,
               h_front, v_front) > max16 + 1:
            raise EdidError("timing values do not fit a DisplayID Type I record")
        pclk = (ml.clock_khz + 5) // 10      # round half up to 10 kHz units
        if not (1 <= pclk <= 0x1000000):
            raise EdidError("pixel clock does not fit a DisplayID Type I record")

        r = bytearray(20)
        clk = pclk - 1
        r[0] = clk & 0xFF
        r[1] = (clk >> 8) & 0xFF
        r[2] = (clk >> 16) & 0xFF
        # Flags: bits 0-3 aspect ratio; bit 4 interlaced; bit 7 preferred.
        r[3] = _type1_aspect(ml.hdisplay, ml.vdisplay)
        for offset, value in ((4, ml.hdisplay), (6, h_blank),
                              (10, h_sync), (12, ml.vdisplay),
                              (14, v_blank), (18, v_sync)):
            v = value - 1
            r[offset] = v & 0xFF
            r[offset + 1] = (v >> 8) & 0xFF
        hf = (h_front - 1) | (LINE_PIXELS if ml.hsync_positive else 0)
        r[8] = hf & 0xFF
        r[9] = (hf >> 8) & 0xFF
        vf = (v_front - 1) | (LINE_PIXELS if ml.vsync_positive else 0)
        r[16] = vf & 0xFF
        r[17] = (vf >> 8) & 0xFF
        return bytes(r)

    @staticmethod
    def decode_type1(r: bytes) -> EdidMode | None:
        if len(r) < 20:
            return None
        pclk_khz = ((r[0] | (r[1] << 8) | (r[2] << 16)) + 1) * 10
        hactive = (r[4] | (r[5] << 8)) + 1
        hblank = (r[6] | (r[7] << 8)) + 1
        vactive = (r[12] | (r[13] << 8)) + 1
        vblank = (r[14] | (r[15] << 8)) + 1
        htotal = hactive + hblank
        vtotal = vactive + vblank
        if htotal <= 0 or vtotal <= 0:
            return None
        interlaced = bool(r[3] & 0x10)
        refresh = pclk_khz * 1000.0 / (htotal * vtotal)
        if interlaced:
            vactive *= 2
            refresh *= 2
        return EdidMode(width=hactive, height=vactive, refresh=refresh,
                        pixel_clock_khz=pclk_khz)

    # -- base block helpers -----------------------------------------------------

    def _base_descriptor_kind(self, offset: int) -> str:
        d = self.data[offset:offset + 18]
        if d[0] or d[1]:
            return "dtd"
        return {0x10: "dummy", 0xFD: "range", 0xFC: "name",
                0xFF: "serial"}.get(d[3], "other")

    def _free_base_slot(self) -> int | None:
        for offset in BASE_DESCRIPTOR_OFFSETS:
            if self._base_descriptor_kind(offset) == "dummy":
                return offset
        return None

    def _cta_free_dtd_offset(self) -> int | None:
        bi = self._find_extension(CTA_TAG)
        if bi is None:
            return None
        start = bi * BLOCK_SIZE
        dtd_start = self.data[start + 2]
        if dtd_start < 4:                # 0 = no DTDs / no room info
            return None
        pos = start + dtd_start
        end = start + BLOCK_SIZE - 1
        while pos + 18 <= end:
            if self.data[pos] == 0 and self.data[pos + 1] == 0:
                return pos
            pos += 18
        return None

    def physical_size_mm(self) -> tuple[int, int]:
        """(width, height) of the panel in millimetres, or (0, 0)."""
        return self.data[21] * 10, self.data[22] * 10

    # -- DisplayID extension helpers ----------------------------------------------

    def _parse_displayid(self, bi: int) -> tuple[int, list[tuple[int, int, bytes]]]:
        start = bi * BLOCK_SIZE
        version = self.data[start + 1]
        size = min(self.data[start + 2], DISPLAYID_MAX_PAYLOAD)
        end = start + 5 + size
        pos = start + 5
        blobs: list[tuple[int, int, bytes]] = []
        while pos + 3 <= end:
            tag, rev, length = self.data[pos], self.data[pos + 1], self.data[pos + 2]
            if tag == 0 and length == 0:
                break
            length = min(length, end - pos - 3)
            blobs.append((tag, rev, bytes(self.data[pos + 3:pos + 3 + length])))
            pos += 3 + length
        return version, blobs

    def _write_displayid(self, bi: int, version: int,
                         blobs: list[tuple[int, int, bytes]]) -> None:
        payload = b"".join(bytes((t, r, len(p))) + p for t, r, p in blobs)
        if len(payload) > DISPLAYID_MAX_PAYLOAD:
            raise EdidError("DisplayID extension is full")
        start = bi * BLOCK_SIZE
        block = bytearray(BLOCK_SIZE)
        block[0] = DISPLAYID_TAG
        block[1] = version
        block[2] = len(payload)
        block[5:5 + len(payload)] = payload
        self.data[start:start + BLOCK_SIZE] = block
        self._fix_displayid_section_checksum(bi)
        self.data[start + 127] = (-sum(self.data[start:start + 127])) & 0xFF

    @staticmethod
    def _with_type1_record(blobs: list[tuple[int, int, bytes]],
                           record: bytes) -> list[tuple[int, int, bytes]]:
        """Append `record` to a Type I data block, or start a new one."""
        out = list(blobs)
        for i, (tag, rev, payload) in enumerate(out):
            if tag == TYPE1_TAG and len(payload) + len(record) <= 255:
                out[i] = (tag, rev, payload + record)
                return out
        out.append((TYPE1_TAG, 0x00, record))
        return out

    @staticmethod
    def _payload_size(blobs: list[tuple[int, int, bytes]]) -> int:
        return sum(3 + len(p) for _, _, p in blobs)

    def _add_type1_record(self, record: bytes) -> None:
        # First try to fit the record in an existing DisplayID extension.
        for bi in range(1, self.block_count):
            if self.extension_tag(bi) != DISPLAYID_TAG:
                continue
            version, blobs = self._parse_displayid(bi)
            candidate = self._with_type1_record(blobs, record)
            if self._payload_size(candidate) <= DISPLAYID_MAX_PAYLOAD:
                self._write_displayid(bi, version, candidate)
                return

        # None had room: add another DisplayID extension block.
        if self.block_count >= MAX_BLOCKS:
            raise EdidError(
                "the EDID is full (4 blocks, the maximum) and has no room "
                "for another mode; remove an existing custom mode or free a "
                "base timing slot")
        self.data.extend(bytes(BLOCK_SIZE))
        bi = self.block_count - 1
        self._write_displayid(bi, 0x12,
                              [(TYPE1_TAG, 0x00, record)])
        self.data[126] = self.block_count - 1

    # -- public inspection ---------------------------------------------------------

    def monitor_info(self) -> MonitorInfo:
        """Identity and declared limits from the base block."""
        d = self.data
        packed = (d[8] << 8) | d[9]
        letters = [((packed >> shift) & 0x1F) + ord("A") - 1
                   for shift in (10, 5, 0)]
        manufacturer = "".join(chr(c) for c in letters) \
            if packed and all(ord("A") <= c <= ord("Z") for c in letters) else ""

        version_major, version_minor = d[18], d[19]
        fields = {
            "manufacturer": manufacturer,
            "product_code": d[10] | (d[11] << 8),
            "serial_number": int.from_bytes(d[12:16], "little"),
            "week": d[16] if d[16] != 0xFF else 0,
            "year": d[17] + 1990 if d[17] else 0,
            "edid_version": f"{version_major}.{version_minor}",
            "width_cm": d[21],
            "height_cm": d[22],
        }

        for offset in BASE_DESCRIPTOR_OFFSETS:
            desc = d[offset:offset + 18]
            if desc[0] or desc[1]:
                continue                 # a timing, not a description
            tag = desc[3]
            if tag in (0xFC, 0xFF):
                text = bytes(desc[5:18]).split(b"\n", 1)[0].decode(
                    "ascii", "replace").strip()
                fields["name" if tag == 0xFC else "serial_text"] = text
            elif tag == 0xFD:
                flags = desc[4] if version_major >= 1 and (
                    version_major, version_minor) >= (1, 4) else 0
                v_max_off = 255 if flags & 0x02 else 0
                v_min_off = 255 if flags & 0x01 else 0
                h_max_off = 255 if flags & 0x08 else 0
                h_min_off = 255 if flags & 0x04 else 0
                max_clock = desc[9]
                if max_clock == 0xFF:    # EDID 1.4: byte 12 holds the value
                    max_clock = desc[12]
                fields.update(
                    min_vrefresh=desc[5] + v_min_off,
                    max_vrefresh=desc[6] + v_max_off,
                    min_hsync_khz=desc[7] + h_min_off,
                    max_hsync_khz=desc[8] + h_max_off,
                    max_pixel_clock_mhz=max_clock * 10 if max_clock != 0xFF else 0,
                )
        return MonitorInfo(**fields)

    def modes(self) -> list[EdidMode]:
        """All timings explicitly described by the EDID."""
        found: list[EdidMode] = []
        for offset in BASE_DESCRIPTOR_OFFSETS:
            mode = self.decode_dtd(self.data[offset:offset + 18])
            if mode:
                found.append(EdidMode(mode.width, mode.height, mode.refresh,
                                      mode.pixel_clock_khz, "base-dtd"))

        bi = self._find_extension(CTA_TAG)
        if bi is not None:
            start = bi * BLOCK_SIZE
            dtd_start = self.data[start + 2]
            if dtd_start >= 4:
                pos = start + dtd_start
                end = start + BLOCK_SIZE - 1
                while pos + 18 <= end:
                    mode = self.decode_dtd(self.data[pos:pos + 18])
                    if not mode:
                        break
                    found.append(EdidMode(mode.width, mode.height, mode.refresh,
                                          mode.pixel_clock_khz, "cta-dtd"))
                    pos += 18

        for bi in range(1, self.block_count):
            if self.extension_tag(bi) != DISPLAYID_TAG:
                continue
            _, blobs = self._parse_displayid(bi)
            for tag, _, payload in blobs:
                if tag != TYPE1_TAG:
                    continue
                for i in range(0, len(payload) - 19, 20):
                    mode = self.decode_type1(payload[i:i + 20])
                    if mode:
                        found.append(EdidMode(mode.width, mode.height, mode.refresh,
                                              mode.pixel_clock_khz, "displayid"))
        return found

    # -- public patching -------------------------------------------------------------

    def fits_dtd(self, ml: Modeline) -> bool:
        try:
            self.encode_dtd(ml, *self.physical_size_mm())
            return True
        except EdidError:
            return False

    def add_mode(self, ml: Modeline) -> str:
        """Add a timing to the EDID and return where it was placed.

        The return value is ``"base-dtd"``, ``"cta-dtd"`` or ``"displayid"``.
        Note that checksums are only repaired by :meth:`to_bytes` /
        :meth:`fix_checksums`.
        """
        if self.fits_dtd(ml):
            dtd = self.encode_dtd(ml, *self.physical_size_mm())
            offset = self._free_base_slot()
            if offset is not None:
                self.data[offset:offset + 18] = dtd
                return "base-dtd"
            offset = self._cta_free_dtd_offset()
            if offset is not None:
                self.data[offset:offset + 18] = dtd
                return "cta-dtd"
        self._add_type1_record(self.encode_type1(ml))
        return "displayid"

    def find_mode(self, ml: Modeline) -> EdidMode | None:
        """Return an existing record with the same geometry, if any."""
        for mode in self.modes():
            if (mode.width, mode.height) == (ml.hdisplay, ml.vdisplay) \
                    and abs(mode.pixel_clock_khz - ml.clock_khz) <= 250:
                return mode
        return None


def describe_placement(placement: str) -> str:
    return {
        "base-dtd": "detailed timing descriptor in the base block",
        "cta-dtd": "detailed timing descriptor in the CTA-861 extension",
        "displayid": "DisplayID Type I timing record",
    }.get(placement, placement)
