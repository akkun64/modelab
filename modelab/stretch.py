"""Forcing KWin to stretch a lower resolution across the whole panel.

KWin only turns on the GPU scaler for internal laptop panels
(``DrmPipeline::prepareAtomicModeset`` checks ``isInternal()``) and, while
that pipeline runs, it owns the DRM scaling property.  The same function
checks ``KWIN_DRM_FORCE_SCALING_MODE`` *before* the internal-panel test,
so there are two ways to make external stretching work:

``login``
    Write the variable into the systemd user environment
    (``~/.config/environment.d/modelab-stretch.conf``).  Clean and
    supported; takes effect after logging out and back in.

``live``
    Patch the running KWin.  The variable is read once at startup into a
    static ``std::optional``; we find it by the byte signature of the code
    that reads it and set it to the requested scaling mode, so the next
    resolution change stretches.  No restart, but it lasts only until
    KWin exits.

Supported values for the variable are ``FULL`` (distort to fill, what a
4:3 stretched resolution needs), ``FULL_ASPECT``, ``CENTER`` and
``INTEGER``.  Setting it to ``NONE`` disables the forced scaling.
"""

from __future__ import annotations

import os
import re
import struct

ENV_VAR = "KWIN_DRM_FORCE_SCALING_MODE"
ENVIRONMENT_D_FILE = "~/.config/environment.d/modelab-stretch.conf"

# Values as the DRM scaling enum (0 = none/auto, 1 = full, 2 = center,
# 3 = full aspect).  ``integer`` is not part of the enum we poke, so the
# live patch only supports the first four names.
VALUES = {"none": 0, "off": 0, "full": 1, "center": 2, "full_aspect": 3}
LIVE_SUPPORTED = ("off", "full", "center", "full_aspect")

# The read site in DrmPipeline::prepareAtomicModeset compiles to:
#   cmpb $0x0, [rip+engaged]     80 3D ?? ?? ?? ?? 00     s_forceScalingMode.has_value()
#   je   <else branch>           0F 84 ?? ?? ?? ??
#   mov  r8, [rip+value]         4C 8B 05 ?? ?? ?? ??     *s_forceScalingMode
# The two RIP-relative displacements give the addresses of the optional's
# engaged byte and its value.  Matching by pattern rather than a fixed
# offset keeps working when KWin is rebuilt, and simply fails to match
# (rather than corrupting anything) if the code changes.
_SIGNATURE = re.compile(
    rb"\x80\x3d(....)\x00"      # cmpb $0, [rip+disp32]   -> engaged
    rb".{0,24}?"               # the conditional jump in between
    rb"\x4c\x8b\x05(....)",     # mov r8, [rip+disp32]    -> value
    re.DOTALL)


def persistent_path(home: str | None = None) -> str:
    """Path of the environment.d drop-in for the current user."""
    base = os.path.expanduser(home if home is not None else "~")
    # environment.d is read from $XDG_CONFIG_HOME or ~/.config.
    config_home = os.environ.get("XDG_CONFIG_HOME") if home is None else ""
    if config_home:
        return os.path.join(config_home, "environment.d",
                            "modelab-stretch.conf")
    return os.path.join(base, ".config", "environment.d",
                        "modelab-stretch.conf")


def persistent_value(path: str | None = None) -> str | None:
    """The scaling value persisted for future logins, or None."""
    try:
        with open(path or persistent_path()) as f:
            m = re.search(rf"^\s*{ENV_VAR}=(\w+)\s*$", f.read(), re.MULTILINE)
            return m.group(1) if m else None
    except OSError:
        return None


def write_persistent(value: str = "FULL", path: str | None = None) -> str:
    """Save the env var for future logins.  Returns the file path."""
    value = value.upper()
    if value not in ("FULL", "FULL_ASPECT", "CENTER", "INTEGER"):
        raise ValueError(f"unsupported scaling value: {value!r}")
    target = path or persistent_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w") as f:
        f.write("# Managed by ModeLab.  Read by the systemd user session and\n"
                "# inherited by KWin, so a resolution smaller than the panel is\n"
                "# scaled, on external monitors too.  Delete this file to undo.\n"
                f"{ENV_VAR}={value}\n")
    return target


def remove_persistent(path: str | None = None) -> bool:
    try:
        os.remove(path or persistent_path())
        return True
    except OSError:
        return False


def enum_value(value: str) -> int:
    key = str(value).lower()
    if key not in VALUES:
        raise ValueError(f"unsupported scaling value: {value!r}")
    return VALUES[key]


# ---------------------------------------------------------------------------
# Locating the static inside a libkwin image (pure helpers, testable)
# ---------------------------------------------------------------------------

def find_static(code: bytes) -> tuple[int, int] | None:
    """Locate the optional's ``(engaged offset, value offset)`` in `code`.

    ``code`` is the file image of libkwin (or a slice of it mapped at
    file offset == virtual address, which is how its loadable segments
    are laid out).  RIP-relative references are resolved against each
    instruction's own offset.  The optional's engaged byte sits 8 bytes
    above its value, so matches where the two are not 8 apart are
    rejected as coincidences.
    """
    for m in _SIGNATURE.finditer(code):
        engaged = (m.start() + 7) + struct.unpack("<i", m.group(1))[0]
        mov_start = m.start(2) - 3
        value = (mov_start + 7) + struct.unpack("<i", m.group(2))[0]
        if engaged - value == 8:
            return engaged, value
    return None


def _live_supported(value: str) -> str:
    key = str(value).lower()
    if key not in LIVE_SUPPORTED:
        raise ValueError(
            f"the live stretch patch supports {', '.join(LIVE_SUPPORTED)}; "
            f"got {value!r}")
    return key


def build_live_patch_script(value: str = "full") -> str:
    """A root script that flips the running KWin's scaling static.

    The script reads libkwin's executable mapping straight out of the
    compositor's memory, finds the target by byte signature and writes
    the enum value.  If the signature is not there it changes nothing.
    """
    key = _live_supported(value)
    enum = VALUES[key]
    # The only f-string substitutions are the numeric enum and the regex
    # text; braces for Python code below are left literal.
    return f'''#!/usr/bin/env python3
"""Force KWin's DRM scaling mode by patching the running compositor.

ModeLab helper (runs as root).  Locates the static std::optional that
holds KWIN_DRM_FORCE_SCALING_MODE by the byte signature of the code
that reads it, then sets it so the next mode change is scaled.  Does
nothing if the pattern is not present.
"""
import os
import re
import struct
import sys

ENUM = {enum}
SIG = re.compile(
    rb"\\x80\\x3d(....)\\x00.{{0,24}}?\\x4c\\x8b\\x05(....)", re.DOTALL)


def kwin_pid():
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{{entry}}/comm") as f:
                if f.read().strip() == "kwin_wayland":
                    return int(entry)
        except OSError:
            pass
    return None


def main():
    pid = kwin_pid()
    if pid is None:
        print("kwin_wayland is not running", file=sys.stderr)
        return 1

    # Scan libkwin's executable mapping in the process's address space.
    segment = None
    try:
        with open(f"/proc/{{pid}}/maps") as maps:
            for line in maps:
                if "libkwin.so" in line and "r-xp" in line:
                    start, end = line.split()[0].split("-")
                    segment = (int(start, 16), int(end, 16))
                    break
    except OSError as exc:
        print(f"cannot read process maps: {{exc}}", file=sys.stderr)
        return 1
    if segment is None:
        print("libkwin code segment is not mapped", file=sys.stderr)
        return 1

    start, end = segment
    try:
        with open(f"/proc/{{pid}}/mem", "rb") as mem:
            mem.seek(start)
            code = mem.read(end - start)
    except OSError as exc:
        print(f"cannot read process memory (need root?): {{exc}}",
              file=sys.stderr)
        return 1

    engaged = value = None
    for m in SIG.finditer(code):
        e = (start + m.start() + 7) + struct.unpack("<i", m.group(1))[0]
        v = (start + m.start(2) - 3 + 7) + struct.unpack("<i", m.group(2))[0]
        if e - v == 8:
            engaged, value = e, v
            break
    if engaged is None:
        print("scaling signature not found -- this KWin version is not "
              "supported by the live patch (or no longer needs it)",
              file=sys.stderr)
        return 2

    try:
        with open(f"/proc/{{pid}}/mem", "r+b") as mem:
            mem.seek(value)
            mem.write(bytes([ENUM]))
            mem.seek(engaged)
            mem.write(b"\\x01" if ENUM else b"\\x00")
    except OSError as exc:
        print(f"cannot patch KWin: {{exc}}", file=sys.stderr)
        return 1
    print(f"patched: DRM scaling forced to enum {{ENUM}} "
          f"(0=off 1=full 2=center 3=full-aspect)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''


def build_live_unpatch_script() -> str:
    """A root script that clears the forced scaling (back to automatic)."""
    return build_live_patch_script("off")
