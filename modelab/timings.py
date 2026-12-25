"""VESA display timing calculations.

Four timing formulas are implemented:

``cvt``
    VESA CVT 1.1 with standard (full) blanking.
``cvt-rb``
    VESA CVT reduced blanking v1 (160 px horizontal blanking).
``cvt-rb2``
    VESA CVT 1.2 reduced blanking v2 (80 px horizontal blanking, 1 px /
    1 kHz granularity, lowest pixel clock).  The best default for modern
    LCD panels and for overclocking.
``gtf``
    VESA Generalized Timing Formula.  Older CRT monitors were built
    around these timings, so they are often the right choice for one.

The CVT and CVT-RB results deliberately follow the reference libxcvt
0.1.3 implementation, because that is what ``cvt(1)``, KWin and Mutter
use to generate timings too.  That includes its quirks: the horizontal
sync width is 8% of the total width rounded down to a multiple of 8,
widths are rounded down to a multiple of 8, and 1366x768 is
special-cased back to 1366.  (libxcvt 0.1.2 used an older, slightly
different horizontal-sync rounding and minimum back porch.)
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

STANDARDS = ("cvt", "cvt-rb", "cvt-rb2", "gtf")

STANDARD_LABELS = {
    "cvt": "CVT (standard blanking)",
    "cvt-rb": "CVT-RB (reduced blanking v1)",
    "cvt-rb2": "CVT-RBv2 (reduced blanking v2, recommended)",
    "gtf": "GTF (CRT monitors)",
}

STANDARD_DESCRIPTIONS = {
    "cvt": "VESA CVT 1.1 with full blanking.  Highest pixel clock; "
           "what analog/CRT-era equipment and some scalers expect.",
    "cvt-rb": "VESA CVT reduced blanking v1.  Fixed 160-pixel horizontal "
              "blanking; what `cvt -r` and KDE's 'reduced' option produce.",
    "cvt-rb2": "VESA CVT 1.2 reduced blanking v2.  Fixed 80-pixel horizontal "
               "blanking and the lowest pixel clock.  Best for modern panels "
               "and refresh-rate overclocking.",
    "gtf": "VESA Generalized Timing Formula.  Generous blanking intervals "
           "that CRT monitors were designed around.",
}


def _f32(value: float) -> float:
    """Round a Python float to IEEE-754 single precision."""
    return struct.unpack("<f", struct.pack("<f", float(value)))[0]


@dataclass(frozen=True)
class Modeline:
    """A complete progressive video timing (all pixel values in pixels)."""

    clock_khz: int
    hdisplay: int
    hsync_start: int
    hsync_end: int
    htotal: int
    vdisplay: int
    vsync_start: int
    vsync_end: int
    vtotal: int
    hsync_positive: bool
    vsync_positive: bool

    # -- derived values ----------------------------------------------------

    @property
    def clock_mhz(self) -> float:
        return self.clock_khz / 1000.0

    @property
    def refresh(self) -> float:
        """Actual refresh rate implied by the (rounded) pixel clock."""
        return self.clock_khz * 1000.0 / (self.htotal * self.vtotal)

    # Alias used in a few places for readability.
    actual_refresh = refresh

    @property
    def hsync_khz(self) -> float:
        return self.clock_khz / self.htotal

    @property
    def flags(self) -> str:
        return ("+hsync" if self.hsync_positive else "-hsync") + " " + \
               ("+vsync" if self.vsync_positive else "-vsync")

    @property
    def hblank(self) -> int:
        return self.htotal - self.hdisplay

    @property
    def vblank(self) -> int:
        return self.vtotal - self.vdisplay

    @property
    def hsync_width(self) -> int:
        return self.hsync_end - self.hsync_start

    @property
    def vsync_width(self) -> int:
        return self.vsync_end - self.vsync_start

    def geometry(self) -> tuple[int, ...]:
        """The timing numbers without the pixel clock."""
        return (self.hdisplay, self.hsync_start, self.hsync_end, self.htotal,
                self.vdisplay, self.vsync_start, self.vsync_end, self.vtotal)

    def same_timing(self, other: "Modeline", clock_tolerance_khz: int = 0) -> bool:
        return (self.geometry() == other.geometry()
                and abs(self.clock_khz - other.clock_khz) <= clock_tolerance_khz)

    # -- formatting --------------------------------------------------------

    def timing_string(self) -> str:
        """Everything after the quoted name in an xorg Modeline."""
        if self.clock_khz % 10 == 0:
            clock = f"{self.clock_mhz:.2f}"
        else:
            clock = f"{self.clock_mhz:.3f}"
        return (f"{clock} {self.hdisplay} {self.hsync_start} {self.hsync_end} "
                f"{self.htotal} {self.vdisplay} {self.vsync_start} "
                f"{self.vsync_end} {self.vtotal} {self.flags}")

    def xorg_modeline(self, name: str) -> str:
        return f'Modeline "{name}" {self.timing_string()}'

    def xrandr_args(self) -> list[str]:
        """Arguments for ``xrandr --newmode <name> ...``."""
        return self.timing_string().split()

    def to_dict(self) -> dict:
        return {
            "clock_khz": self.clock_khz,
            "clock_mhz": round(self.clock_mhz, 3),
            "hdisplay": self.hdisplay,
            "hsync_start": self.hsync_start,
            "hsync_end": self.hsync_end,
            "htotal": self.htotal,
            "vdisplay": self.vdisplay,
            "vsync_start": self.vsync_start,
            "vsync_end": self.vsync_end,
            "vtotal": self.vtotal,
            "hsync_positive": self.hsync_positive,
            "vsync_positive": self.vsync_positive,
            "refresh": round(self.refresh, 4),
            "hsync_khz": round(self.hsync_khz, 3),
            "timing_string": self.timing_string(),
        }


# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

H_GRANULARITY = 8           # character cell width for CVT / GTF

# CVT 1.1
CVT_MIN_V_PORCH = 3
CVT_MIN_V_BPORCH = 6
CVT_MIN_VSYNC_BP_US = 550.0
CVT_HSYNC_PERCENT = 8
CVT_C_PRIME = 30.0          # ((40 - 20) * 128 / 256) + 20
CVT_M_PRIME = 300.0         # 600 * 128 / 256
CVT_CLOCK_STEP_KHZ = 250

# CVT reduced blanking v1
RB_MIN_VBLANK_US = 460.0
RB_H_BLANK = 160
RB_H_SYNC = 32
RB_V_FPORCH = 3

# CVT 1.2 reduced blanking v2
RB2_MIN_VBLANK_US = 460.0
RB2_H_BLANK = 80
RB2_H_FPORCH = 8
RB2_H_SYNC = 32
RB2_VSYNC = 8
RB2_V_BPORCH = 6

# GTF
GTF_MIN_V_PORCH = 1
GTF_VSYNC_LINES = 3
GTF_MIN_VSYNC_BP_US = 550.0
GTF_HSYNC_PERCENT = 8.0
GTF_CLOCK_STEP_KHZ = 10


class TimingError(ValueError):
    """The requested mode cannot be produced by this timing formula."""


def _validate_request(width: int, height: int, refresh: float) -> None:
    if width < 16 or height < 16:
        raise TimingError("resolution too small (minimum is 16x16)")
    if width > 16384 or height > 16384:
        raise TimingError("resolution too large (maximum is 16384x16384)")
    if not (refresh > 0) or refresh != refresh:  # also rejects NaN
        raise TimingError("refresh rate must be positive")
    if refresh > 2000:
        raise TimingError("refresh rate is unreasonably high")


def _vsync_width(width: int, height: int) -> int:
    """VSync pulse width from the aspect ratio, per the CVT/GTF tables."""
    if height % 3 == 0 and height * 4 // 3 == width:
        return 4
    if height % 9 == 0 and height * 16 // 9 == width:
        return 5
    if height % 10 == 0 and height * 16 // 10 == width:
        return 6
    if height % 4 == 0 and height * 5 // 4 == width:
        return 7
    if height % 9 == 0 and height * 15 // 9 == width:
        return 7
    return 10


# ---------------------------------------------------------------------------
# CVT 1.1 (full blanking) - bit-compatible with libxcvt 0.1.3 float arithmetic
# ---------------------------------------------------------------------------

def cvt(width: int, height: int, refresh: float) -> Modeline:
    """VESA CVT 1.1 standard blanking."""
    _validate_request(width, height, refresh)
    vfield = _f32(refresh)
    hdisp = width - width % H_GRANULARITY
    vsync = _vsync_width(hdisp, height)

    inner = _f32(1000000.0 / vfield - CVT_MIN_VSYNC_BP_US)
    hperiod = _f32(inner / (height + CVT_MIN_V_PORCH))
    if hperiod <= 0:
        raise TimingError(
            "refresh rate too high for CVT standard blanking; try CVT-RBv2")

    vsync_bp = int(CVT_MIN_VSYNC_BP_US / hperiod) + 1
    if vsync_bp < vsync + CVT_MIN_V_BPORCH:
        vsync_bp = vsync + CVT_MIN_V_BPORCH
    vtotal = height + vsync_bp + CVT_MIN_V_PORCH

    duty = _f32(CVT_C_PRIME - _f32(CVT_M_PRIME * hperiod) / 1000.0)
    if duty < 20.0:
        duty = 20.0

    hblank = int(_f32(hdisp * duty) / (100.0 - duty))
    hblank -= hblank % (2 * H_GRANULARITY)
    htotal = hdisp + hblank

    hsync_end = hdisp + hblank // 2
    hsync_w = (htotal * CVT_HSYNC_PERCENT) // 100
    hsync_w -= hsync_w % H_GRANULARITY
    hsync_start = hsync_end - hsync_w

    vsync_start = height + CVT_MIN_V_PORCH
    vsync_end = vsync_start + vsync

    clock = int(htotal * 1000.0 / hperiod)
    clock_khz = clock - clock % CVT_CLOCK_STEP_KHZ

    # libxcvt / xf86EdidModes FWXGA quirk: a requested width of 1366 is
    # first rounded to 1360, then promoted back to 1366 with both sync
    # edges shifted one pixel left.
    if hdisp == 1360 and height == 768:
        hdisp = 1366
        hsync_start -= 1
        hsync_end -= 1

    return Modeline(
        clock_khz=clock_khz,
        hdisplay=hdisp,
        hsync_start=hsync_start,
        hsync_end=hsync_end,
        htotal=htotal,
        vdisplay=height,
        vsync_start=vsync_start,
        vsync_end=vsync_end,
        vtotal=vtotal,
        hsync_positive=False,
        vsync_positive=True,
    )


# ---------------------------------------------------------------------------
# CVT reduced blanking v1
# ---------------------------------------------------------------------------

def cvt_rb(width: int, height: int, refresh: float) -> Modeline:
    """VESA CVT reduced blanking v1 (``cvt -r``)."""
    _validate_request(width, height, refresh)
    vfield = _f32(refresh)
    hdisp = width - width % H_GRANULARITY
    vsync = _vsync_width(hdisp, height)

    inner = _f32(1000000.0 / vfield - RB_MIN_VBLANK_US)
    hperiod = _f32(inner / height)
    if hperiod <= 0:
        raise TimingError("refresh rate too high for CVT-RB at this resolution")

    vbi = int(RB_MIN_VBLANK_US / hperiod + 1.0)
    minimum = RB_V_FPORCH + vsync + CVT_MIN_V_BPORCH
    if vbi < minimum:
        vbi = minimum
    vtotal = height + vbi
    htotal = hdisp + RB_H_BLANK

    hsync_end = hdisp + RB_H_BLANK // 2
    hsync_start = hsync_end - RB_H_SYNC
    vsync_start = height + RB_V_FPORCH
    vsync_end = vsync_start + vsync

    clock = int(htotal * 1000.0 / hperiod)
    clock_khz = clock - clock % CVT_CLOCK_STEP_KHZ

    if hdisp == 1360 and height == 768:
        hdisp = 1366
        hsync_start -= 1
        hsync_end -= 1

    return Modeline(
        clock_khz=clock_khz,
        hdisplay=hdisp,
        hsync_start=hsync_start,
        hsync_end=hsync_end,
        htotal=htotal,
        vdisplay=height,
        vsync_start=vsync_start,
        vsync_end=vsync_end,
        vtotal=vtotal,
        hsync_positive=True,
        vsync_positive=False,
    )


# ---------------------------------------------------------------------------
# CVT 1.2 reduced blanking v2
# ---------------------------------------------------------------------------

def cvt_rb2(width: int, height: int, refresh: float) -> Modeline:
    """VESA CVT 1.2 reduced blanking v2 (1 px / 1 kHz granularity)."""
    _validate_request(width, height, refresh)

    hperiod = (1_000_000.0 / refresh - RB2_MIN_VBLANK_US) / height
    if hperiod <= 0:
        raise TimingError("refresh rate too high for CVT-RBv2 at this resolution")

    vbi = int(RB2_MIN_VBLANK_US / hperiod) + 1
    min_vbi = 1 + RB2_VSYNC + RB2_V_BPORCH
    if vbi < min_vbi:
        vbi = min_vbi
    vtotal = height + vbi
    vfp = vbi - RB2_VSYNC - RB2_V_BPORCH

    htotal = width + RB2_H_BLANK
    hsync_start = width + RB2_H_FPORCH
    hsync_end = hsync_start + RB2_H_SYNC

    clock_khz = int(refresh * vtotal * htotal / 1000.0)

    return Modeline(
        clock_khz=clock_khz,
        hdisplay=width,
        hsync_start=hsync_start,
        hsync_end=hsync_end,
        htotal=htotal,
        vdisplay=height,
        vsync_start=height + vfp,
        vsync_end=height + vfp + RB2_VSYNC,
        vtotal=vtotal,
        hsync_positive=True,
        vsync_positive=False,
    )


# ---------------------------------------------------------------------------
# GTF
# ---------------------------------------------------------------------------

def _round_int(value: float) -> int:
    """Round half away from zero, like C's round() used by gtf(1)."""
    return int(value + 0.5) if value >= 0 else int(value - 0.5)


def gtf(width: int, height: int, refresh: float) -> Modeline:
    """VESA Generalized Timing Formula (matches xorg gtf(1))."""
    _validate_request(width, height, refresh)

    hdisplay = _round_int(width / H_GRANULARITY) * H_GRANULARITY
    vdisplay = _round_int(height)

    h_period_est = (((1.0 / refresh) - GTF_MIN_VSYNC_BP_US / 1e6)
                    / (vdisplay + GTF_MIN_V_PORCH) * 1e6)
    if h_period_est <= 0:
        raise TimingError("refresh rate too high for GTF at this resolution")

    vsync_bp = _round_int(GTF_MIN_VSYNC_BP_US / h_period_est)
    if vsync_bp < GTF_VSYNC_LINES + GTF_MIN_V_PORCH:
        vsync_bp = GTF_VSYNC_LINES + GTF_MIN_V_PORCH
    vtotal = vdisplay + vsync_bp + GTF_MIN_V_PORCH

    v_field_rate_est = 1.0 / h_period_est / vtotal * 1e6
    h_period = h_period_est / (refresh / v_field_rate_est)

    duty = CVT_C_PRIME - (CVT_M_PRIME * h_period / 1000.0)
    if duty < 20.0:
        duty = 20.0
    hblank = _round_int(hdisplay * duty / (100.0 - duty)
                        / (2 * H_GRANULARITY)) * (2 * H_GRANULARITY)
    htotal = hdisplay + hblank

    clock_khz = _round_int(htotal / h_period * 1000.0)
    clock_khz = _round_int(clock_khz / GTF_CLOCK_STEP_KHZ) * GTF_CLOCK_STEP_KHZ

    hsync = _round_int(GTF_HSYNC_PERCENT * htotal / 100.0 / H_GRANULARITY) \
        * H_GRANULARITY
    h_front = hblank // 2 - hsync
    if h_front < 0:
        h_front = 0

    return Modeline(
        clock_khz=clock_khz,
        hdisplay=hdisplay,
        hsync_start=hdisplay + h_front,
        hsync_end=hdisplay + h_front + hsync,
        htotal=htotal,
        vdisplay=vdisplay,
        vsync_start=vdisplay + GTF_MIN_V_PORCH,
        vsync_end=vdisplay + GTF_MIN_V_PORCH + GTF_VSYNC_LINES,
        vtotal=vtotal,
        hsync_positive=False,
        vsync_positive=True,
    )


# ---------------------------------------------------------------------------
# Public helpers
# ---------------------------------------------------------------------------

def calc(width: int, height: int, refresh: float, standard: str = "cvt-rb2") -> Modeline:
    """Calculate a modeline with the named timing standard."""
    if standard == "cvt":
        return cvt(width, height, refresh)
    if standard == "cvt-rb":
        return cvt_rb(width, height, refresh)
    if standard == "cvt-rb2":
        return cvt_rb2(width, height, refresh)
    if standard == "gtf":
        return gtf(width, height, refresh)
    raise ValueError(
        f"unknown timing standard {standard!r} (expected one of {', '.join(STANDARDS)})")


_MODELINE_RE = re.compile(r'^\s*(?:modeline\s+)?"[^"]*"\s*(.*)$', re.IGNORECASE)


def parse_modeline(text: str) -> Modeline:
    """Parse a modeline as printed by cvt(1), gtf(1), xrandr or Windows CRU.

    Accepts::

        746.064 2560 2568 2600 2640 1440 1556 1564 1570 +hsync -vsync
        Modeline "2560x1440_144.00" 746.064 2560 2568 2600 2640 ...

    The clock is in MHz; flags are optional (both default to negative).
    """
    raw = text.strip()
    if raw.lower().startswith("modeline"):
        raw = raw[len("modeline"):].strip()
    m = _MODELINE_RE.match(raw)
    if m and raw.lstrip().startswith('"'):
        raw = m.group(1).strip()

    parts = raw.split()
    if len(parts) < 9:
        raise ValueError(
            "expected: clock hdisplay hsync-start hsync-end htotal "
            "vdisplay vsync-start vsync-end vtotal [flags]")
    try:
        clock_khz = int(round(float(parts[0]) * 1000))
        values = [int(p) for p in parts[1:9]]
    except ValueError as exc:
        raise ValueError("clock and the eight timing values must be numbers") from exc

    (hdisplay, hsync_start, hsync_end, htotal,
     vdisplay, vsync_start, vsync_end, vtotal) = values

    # int("1920.5") raises ValueError, so fractional pixel counts are
    # rejected by the conversion above.
    if clock_khz <= 0:
        raise ValueError("pixel clock must be positive")
    if not (0 < hdisplay < hsync_start < hsync_end <= htotal):
        raise ValueError("horizontal values must satisfy 0 < hdisplay < "
                         "hsync-start < hsync-end <= htotal")
    if not (0 < vdisplay < vsync_start < vsync_end <= vtotal):
        raise ValueError("vertical values must satisfy 0 < vdisplay < "
                         "vsync-start < vsync-end <= vtotal")

    flags = " ".join(parts[9:]).lower()
    return Modeline(
        clock_khz=clock_khz,
        hdisplay=hdisplay,
        hsync_start=hsync_start,
        hsync_end=hsync_end,
        htotal=htotal,
        vdisplay=vdisplay,
        vsync_start=vsync_start,
        vsync_end=vsync_end,
        vtotal=vtotal,
        hsync_positive="+hsync" in flags,
        vsync_positive="+vsync" in flags,
    )


def matching_standard(ml: Modeline) -> tuple[str, float] | None:
    """Which timing formula (and requested refresh) reproduces `ml`?

    Returns ``(standard, requested_refresh)`` or ``None``.  The refresh
    rate is searched at a few sensible roundings of the mode's actual
    refresh, because the rounded pixel clock makes the actual rate land
    slightly off the requested one.
    """
    actual = ml.refresh
    candidates = sorted({round(actual), round(actual, 1), round(actual, 2),
                         round(actual, 3), round(actual * 1000 / 1001, 2),
                         round(actual * 1000 / 1001, 3)})
    for standard in STANDARDS:
        for refresh in candidates:
            try:
                candidate = calc(ml.hdisplay, ml.vdisplay, refresh, standard)
            except (ValueError, TimingError):
                continue
            if candidate.same_timing(ml, clock_tolerance_khz=250):
                return standard, refresh
    return None


def standard_name(standard: str) -> str:
    return {"cvt": "CVT", "cvt-rb": "CVT-RB", "cvt-rb2": "CVT-RBv2",
            "gtf": "GTF", "manual": "manual"}.get(standard, standard)


def standard_label(standard: str) -> str:
    """Short human-readable label for a timing standard."""
    return STANDARD_LABELS.get(standard, standard_name(standard))


def mode_name(width: int, height: int, refresh: float) -> str:
    """Mode name in the style cvt(1) uses: 1920x1080_60.00 -> 1920x1080_60"""
    return f"{width}x{height}_{refresh:g}"


def describe_timing(ml: Modeline) -> str:
    """One-line human description of a modeline."""
    return (f"{ml.hdisplay}x{ml.vdisplay} @ {ml.refresh:.3f} Hz, "
            f"{ml.clock_mhz:.3f} MHz pixel clock, "
            f"{ml.hsync_khz:.3f} kHz horizontal ({ml.flags})")
