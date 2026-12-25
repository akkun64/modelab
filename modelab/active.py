"""Exact timings currently scanned out by the kernel.

Display settings round the refresh rate, and none of them say which
blanking formula a mode uses, so near-identical modes (59.94 vs 59.97
vs 60.00 Hz, CVT vs CVT-RB) are hard to tell apart.  The DRM atomic
state in debugfs has the exact mode each CRTC is driving, straight from
the driver::

    crtc[73]: crtc-0
            active=1
            mode: "1920x1080": 60 148500 1920 2008 2052 2200 1080 1084 1089 1125 0x48 0x5
    connector[96]: DP-1
            crtc=crtc-0

The fields are: name, vrefresh, pixel clock (kHz), five horizontal
values, four vertical values, mode type flags, mode flags.  Reading it
needs root (or at least access to the debugfs files).
"""

from __future__ import annotations

import glob
import os
import re

from . import timings
from .timings import Modeline

_MODE_RE = re.compile(
    r'mode:\s*"([^"]*)":\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)'
    r'\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)\s+0x([0-9a-fA-F]+)\s+0x([0-9a-fA-F]+)')
_SECTION_RE = re.compile(r"^(crtc|connector|plane)\[\d+\]:\s*(\S+)")

DRM_MODE_FLAG_PHSYNC = 0x1
DRM_MODE_FLAG_PVSYNC = 0x4
DRM_MODE_FLAG_INTERLACE = 0x10


def parse_state(text: str) -> dict[str, tuple[Modeline, bool]]:
    """Map every active connector name to ``(Modeline, interlaced)``."""
    crtc_modes: dict[str, tuple[Modeline, bool]] = {}
    connector_crtc: dict[str, str] = {}
    section: str | None = None
    crtc_name: str | None = None
    active = False

    for line in text.splitlines():
        header = _SECTION_RE.match(line)
        if header:
            section, crtc_name, active = header.group(1), header.group(2), False
            continue
        stripped = line.strip()
        if section == "crtc":
            if stripped.startswith("active="):
                active = stripped == "active=1"
                continue
            m = _MODE_RE.search(stripped)
            if m and active and crtc_name is not None:
                groups = m.groups()
                values = [int(x) for x in groups[2:11]]
                flags = int(groups[12], 16)
                ml = Modeline(
                    clock_khz=values[0],
                    hdisplay=values[1], hsync_start=values[2],
                    hsync_end=values[3], htotal=values[4],
                    vdisplay=values[5], vsync_start=values[6],
                    vsync_end=values[7], vtotal=values[8],
                    hsync_positive=bool(flags & DRM_MODE_FLAG_PHSYNC),
                    vsync_positive=bool(flags & DRM_MODE_FLAG_PVSYNC))
                crtc_modes[crtc_name] = (ml, bool(flags & DRM_MODE_FLAG_INTERLACE))
        elif section == "connector":
            if stripped.startswith("crtc="):
                crtc = stripped[len("crtc="):]
                if crtc and crtc != "(null)":
                    connector_crtc[crtc_name or ""] = crtc

    return {connector: crtc_modes[crtc]
            for connector, crtc in connector_crtc.items()
            if crtc in crtc_modes}


def identify_standard(ml: Modeline) -> str | None:
    """Which timing formula produced this mode (``cvt-rb2``...), or None."""
    match = timings.matching_standard(ml)
    return match[0] if match else None


def read_all(debugfs: str = "/sys/kernel/debug/dri") -> list[tuple[str, str, Modeline, bool]]:
    """[(minor, connector, mode, interlaced)] for every active output.

    Raises PermissionError when the debugfs state files cannot be read.
    """
    rows: list[tuple[str, str, Modeline, bool]] = []
    pattern = os.path.join(debugfs, "*", "state")
    if not glob.glob(pattern):
        if not os.path.isdir(debugfs):
            raise PermissionError(f"{debugfs} is not accessible")
        return rows
    for path in sorted(glob.glob(pattern)):
        minor = os.path.basename(os.path.dirname(path))
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
        except PermissionError as exc:
            raise PermissionError(path) from exc
        for connector, (ml, interlaced) in parse_state(text).items():
            rows.append((minor, connector, ml, interlaced))
    return rows


def report(debugfs: str = "/sys/kernel/debug/dri") -> str:
    """Human-readable text for ``modelab active``."""
    try:
        rows = read_all(debugfs)
    except PermissionError:
        return ("Reading the active timings needs root. They come from the DRM "
                "debugfs state files.\nRun: sudo modelab active")
    if not rows:
        return (f"No active outputs found in {debugfs}/*/state. Is debugfs "
                "mounted?  (sudo mount -t debugfs none /sys/kernel/debug)")
    lines: list[str] = []
    for minor, connector, ml, interlaced in rows:
        standard = identify_standard(ml)
        lines.append(
            f"{connector} (dri/{minor}): {ml.hdisplay}x{ml.vdisplay}"
            f"{'i' if interlaced else ''} @ {ml.refresh:.4f} Hz, "
            f"{ml.clock_mhz:.3f} MHz pixel clock, {ml.hsync_khz:.3f} kHz horizontal")
        lines.append("    Modeline " + ml.timing_string()
                     + (" Interlace" if interlaced else ""))
        lines.append("    matches: " + (
            timings.standard_name(standard).upper() if standard else
            "no standard formula (EDID-native or custom timings)"))
    return "\n".join(lines)
