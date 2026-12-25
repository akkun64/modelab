"""Host environment detection.

Everything in this module is read-only and best-effort: it finds out
which session type and compositor are running, which GPUs and display
connectors exist, what each connector's EDID says, the current mode of
each output, and which route can deliver custom timings on this setup.
Failures degrade to "unknown" instead of raising.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field

# Process names of Wayland compositors -> friendly names.
WAYLAND_COMPOSITORS = {
    "kwin_wayland": "kwin",
    "gnome-shell": "mutter",
    "mutter": "mutter",
    "sway": "sway",
    "Hyprland": "hyprland",
    "labwc": "labwc",
    "river": "river",
    "niri": "niri",
    "wayfire": "wayfire",
    "cosmic-comp": "cosmic",
    "weston": "weston",
}

WLROOTS_FAMILY = ("sway", "hyprland", "labwc", "river", "niri", "wayfire")

_VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def read_text(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return None


def run_capture(cmd: list[str], timeout: float = 5.0) -> str | None:
    """Run a command and return stdout, or None if it failed."""
    try:
        return subprocess.check_output(
            cmd, stderr=subprocess.DEVNULL, text=True, timeout=timeout,
            env=subprocess_env()).strip()
    except (OSError, subprocess.SubprocessError):
        return None


def subprocess_env() -> dict:
    """Environment for system tools (never inherit an AppImage runtime)."""
    try:
        from .hostenv import clean_env
        return clean_env()
    except Exception:
        return dict(os.environ)


def version_tuple(text: str | None) -> tuple[int, ...]:
    """First X.Y[.Z] in `text` as a tuple of ints, or () if none."""
    if not text:
        return ()
    m = _VERSION_RE.search(text)
    if not m:
        return ()
    return tuple(int(g) for g in m.groups() if g is not None)


def _fmt_version(version: tuple[int, ...]) -> str:
    return ".".join(str(x) for x in version) if version else "unknown"


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Gpu:
    card: str
    driver: str


@dataclass(frozen=True)
class Connector:
    card: str
    name: str
    status: str = "unknown"
    enabled: str = "unknown"
    has_edid: bool = False
    modes: tuple[str, ...] = ()

    @property
    def sysfs_name(self) -> str:
        """DRM connector name as used in sysfs, e.g. ``card1-DP-1``."""
        return f"{self.card}-{self.name}"

    @property
    def sysfs_path(self) -> str:
        return f"/sys/class/drm/{self.sysfs_name}"

    @property
    def is_connected(self) -> bool:
        return self.status == "connected"


@dataclass
class Environment:
    session_type: str = "unknown"        # x11 / wayland / unknown
    desktop: str = ""                    # raw XDG_CURRENT_DESKTOP
    compositor: str = "unknown"
    compositor_version: tuple[int, ...] = ()
    gpus: list[Gpu] = field(default_factory=list)
    connectors: list[Connector] = field(default_factory=list)
    kernel_release: str = ""
    kernel_version: tuple[int, ...] = ()
    lockdown: str = "unknown"            # none / integrity / confidentiality
    initramfs_tool: str = ""
    bootloader: str = "unknown"
    nvidia_version: tuple[int, ...] = ()
    nvidia_drm_modeset: bool = False

    # -- convenience -------------------------------------------------------

    @property
    def drivers(self) -> list[str]:
        return sorted({g.driver for g in self.gpus})

    @property
    def has_nvidia(self) -> bool:
        return "nvidia" in self.drivers

    def connected_connectors(self) -> list[Connector]:
        return [c for c in self.connectors if c.is_connected]

    @property
    def is_wlroots_family(self) -> bool:
        return self.compositor in WLROOTS_FAMILY

    @property
    def kde_custom_modes_available(self) -> bool:
        """kscreen-doctor addCustomMode landed in Plasma/KWin 6.6."""
        return self.compositor == "kwin" and self.compositor_version >= (6, 6)

    @property
    def nvidia_edid_override_ok(self) -> bool:
        """drm.edid_firmware is honoured by NVIDIA >= 535 + kernel >= 6.2."""
        return (self.nvidia_version >= (535,)
                and self.kernel_version >= (6, 2)
                and self.nvidia_drm_modeset)

    def native_method(self, standard: str) -> str | None:
        """How the display server itself can apply these timings, or None.

        The return value is one of ``x11``, ``kwin``, ``sway``,
        ``hyprland``, ``wlroots``; None means an EDID override is needed.
        """
        if self.session_type == "x11":
            return "x11"                 # xrandr accepts a full modeline
        if self.session_type != "wayland":
            return None
        if self.has_nvidia:
            return None                  # NVIDIA rejects custom Wayland modes
        if self.compositor in ("sway", "hyprland"):
            return self.compositor       # both accept a full modeline
        if self.compositor == "kwin":
            # kscreen-doctor takes width/height/refresh plus full or
            # reduced blanking; KWin computes the timing with libxcvt.
            if self.kde_custom_modes_available and standard in ("cvt", "cvt-rb"):
                return "kwin"
            return None
        if self.is_wlroots_family:
            # wlr-randr's --custom-mode computes CVT (full blanking) only.
            return "wlroots" if standard == "cvt" else None
        return None                      # GNOME, COSMIC, unknown

    def delivery_method(self, standard: str) -> str:
        return self.native_method(standard) or "edid"

    def why_not_native(self, standard: str) -> str:
        """Short explanation of why the compositor cannot apply the mode."""
        pretty = {"cvt": "CVT", "cvt-rb": "CVT-RB", "cvt-rb2": "CVT-RBv2",
                  "gtf": "GTF"}.get(standard, standard)
        if self.session_type == "x11":
            return "X11 is handled through xrandr and xorg.conf"
        if self.has_nvidia:
            return ("the NVIDIA driver does not accept custom modes from "
                    "Wayland compositors")
        if self.compositor == "kwin":
            if not self.kde_custom_modes_available:
                return (f"KDE Plasma {_fmt_version(self.compositor_version)} "
                        "cannot add custom modes (that needs Plasma 6.6 or newer)")
            return f"KWin cannot generate {pretty} timings"
        if self.is_wlroots_family:
            return (f"{self.compositor} only generates CVT timings with full "
                    "blanking through wlr-randr")
        if self.compositor == "mutter":
            return "GNOME cannot add custom modes"
        if self.compositor == "cosmic":
            return "custom modes are currently broken in COSMIC"
        return f"{self.compositor} cannot add custom modes"


# ---------------------------------------------------------------------------
# Session / compositor detection
# ---------------------------------------------------------------------------

def runtime_dir(environ: dict | None = None) -> str:
    env = os.environ if environ is None else environ
    return env.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"


def wayland_socket_present(environ: dict | None = None) -> bool:
    """True if a compositor is serving a Wayland socket for this user."""
    env = os.environ if environ is None else environ
    runtime = runtime_dir(env)
    named = env.get("WAYLAND_DISPLAY")
    if named:
        path = named if named.startswith("/") else os.path.join(runtime, named)
        if os.path.exists(path):
            return True
    for path in glob.glob(os.path.join(runtime, "wayland-*")):
        if not path.endswith(".lock"):
            return True
    return False


def running_compositor(uid: int | None = None) -> str:
    """Name of the Wayland compositor this user runs, or ''."""
    uid = os.getuid() if uid is None else uid
    try:
        entries = os.listdir("/proc")
    except OSError:
        return ""
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            if os.stat(f"/proc/{entry}").st_uid != uid:
                continue
            with open(f"/proc/{entry}/comm") as f:
                comm = f.read().strip()
        except OSError:
            continue
        if comm in WAYLAND_COMPOSITORS:
            return WAYLAND_COMPOSITORS[comm]
    return ""


def detect_session_type(environ: dict | None = None,
                        socket_check=None, compositor_check=None) -> str:
    """Return ``x11``, ``wayland`` or ``unknown``.

    The environment variables are not trusted on their own.  A launcher
    can drop WAYLAND_DISPLAY, and under XWayland DISPLAY is set and
    xrandr appears to work -- but it only changes the XWayland server,
    so the X11 route is a dead end there.  If this user has a compositor
    serving Wayland, it is a Wayland session whatever the variables say.
    """
    env = os.environ if environ is None else environ
    socket_check = socket_check or (lambda: wayland_socket_present(env))
    compositor_check = compositor_check or running_compositor
    session = env.get("XDG_SESSION_TYPE", "").lower()

    if env.get("WAYLAND_DISPLAY") and socket_check():
        return "wayland"
    if session == "wayland":
        return "wayland"
    if socket_check() and compositor_check():
        return "wayland"
    if session == "x11" or env.get("DISPLAY"):
        return "x11"
    return "unknown"


def compositor_version(name: str, runner=None) -> tuple[int, ...]:
    """Version of the running compositor, or () if it cannot be found."""
    runner = runner or run_capture
    probes = {
        "kwin": (["kwin_wayland", "--version"], ["kwin_x11", "--version"],
                 ["plasmashell", "--version"]),
        "mutter": (["gnome-shell", "--version"], ["mutter", "--version"]),
        "sway": (["sway", "--version"],),
        "hyprland": (["hyprctl", "version"], ["Hyprland", "--version"]),
        "labwc": (["labwc", "--version"],),
        "river": (["river", "--version"],),
        "niri": (["niri", "--version"],),
        "wayfire": (["wayfire", "--version"],),
    }.get(name, ())
    for probe in probes:
        version = version_tuple(runner(probe))
        if version:
            return version
    return ()


def detect_compositor(environ: dict | None = None, session_type: str = "unknown",
                      running=None, version_of=None) -> tuple[str, tuple[int, ...]]:
    env = os.environ if environ is None else environ
    desktop = env.get("XDG_CURRENT_DESKTOP", "")
    low = desktop.lower()
    running = running or running_compositor
    version_of = version_of or compositor_version

    if env.get("HYPRLAND_INSTANCE_SIGNATURE") or "hyprland" in low:
        return "hyprland", version_of("hyprland")
    if env.get("SWAYSOCK") or low == "sway":
        return "sway", version_of("sway")
    if "kde" in low or "plasma" in low:
        return "kwin", version_of("kwin")
    if "gnome" in low:
        return "mutter", version_of("mutter")
    if "cosmic" in low:
        return "cosmic", ()
    for name in ("river", "labwc", "niri", "wayfire"):
        if name in low:
            return name, version_of(name)

    if session_type == "wayland":
        name = running()
        if name:
            return name, version_of(name)
    if session_type == "x11":
        return "x11", ()
    return (low or "unknown"), ()


# ---------------------------------------------------------------------------
# Hardware discovery
# ---------------------------------------------------------------------------

def list_gpus(sysfs: str = "/sys/class/drm") -> list[Gpu]:
    gpus: list[Gpu] = []
    for card_path in sorted(glob.glob(os.path.join(sysfs, "card[0-9]*"))):
        card = os.path.basename(card_path)
        if "-" in card:                  # connector entry, not a card
            continue
        try:
            driver = os.path.basename(
                os.readlink(os.path.join(card_path, "device", "driver")))
        except OSError:
            continue
        gpus.append(Gpu(card=card, driver=driver))
    return gpus


def list_connectors(sysfs: str = "/sys/class/drm") -> list[Connector]:
    connectors: list[Connector] = []
    for path in sorted(glob.glob(os.path.join(sysfs, "card[0-9]*-*"))):
        base = os.path.basename(path)
        card, _, name = base.partition("-")
        if name.startswith("Writeback"):
            continue                     # not a display output
        try:
            with open(os.path.join(path, "edid"), "rb") as f:
                has_edid = len(f.read()) >= 128
        except OSError:
            has_edid = False
        modes = tuple((read_text(os.path.join(path, "modes")) or "").split())
        connectors.append(Connector(
            card=card, name=name,
            status=read_text(os.path.join(path, "status")) or "unknown",
            enabled=read_text(os.path.join(path, "enabled")) or "unknown",
            has_edid=has_edid, modes=modes))
    return connectors


def detect_lockdown() -> str:
    raw = read_text("/sys/kernel/security/lockdown")
    if not raw:
        return "unknown"
    m = re.search(r"\[(\w+)\]", raw)
    return m.group(1) if m else "unknown"


def detect_initramfs_tool() -> str:
    for tool in ("mkinitcpio", "dracut", "update-initramfs"):
        if shutil.which(tool):
            return tool
    return ""


def detect_bootloader() -> str:
    if os.path.isdir("/boot/loader/entries"):
        return "systemd-boot"
    if os.path.exists("/etc/default/grub") or os.path.exists("/boot/grub/grub.cfg"):
        return "grub"
    return "unknown"


def detect() -> Environment:
    env = Environment()
    env.session_type = detect_session_type()
    env.desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    env.compositor, env.compositor_version = detect_compositor(
        os.environ, env.session_type)
    env.gpus = list_gpus()
    env.connectors = list_connectors()
    env.kernel_release = os.uname().release
    env.kernel_version = version_tuple(env.kernel_release)
    env.lockdown = detect_lockdown()
    env.initramfs_tool = detect_initramfs_tool()
    env.bootloader = detect_bootloader()
    env.nvidia_version = version_tuple(read_text("/sys/module/nvidia/version"))
    env.nvidia_drm_modeset = \
        read_text("/sys/module/nvidia_drm/parameters/modeset") == "Y"
    return env


# ---------------------------------------------------------------------------
# DRM helpers
# ---------------------------------------------------------------------------

def drm_minor(card: str, sysfs: str = "/sys/class/drm") -> int:
    """DRM minor number for a card name like ``card1``."""
    dev = read_text(os.path.join(sysfs, card, "dev"))
    if dev and ":" in dev:
        try:
            return int(dev.rsplit(":", 1)[1])
        except ValueError:
            pass
    m = re.fullmatch(r"card(\d+)", card)
    if not m:
        raise ValueError(f"not a DRM card name: {card!r}")
    return int(m.group(1))


def find_connector(env: Environment, output: str) -> Connector | None:
    """The DRM connector behind an output name.

    On NVIDIA X11 the xrandr name (``DP-0``) can differ from the DRM
    name (``DP-1``); when there is exactly one connected connector, fall
    back to it.
    """
    for c in env.connectors:
        if c.name == output:
            return c
    connected = env.connected_connectors()
    if len(connected) == 1:
        return connected[0]
    return None


# ---------------------------------------------------------------------------
# Current mode detection
# ---------------------------------------------------------------------------

def parse_xrandr_current(output: str, text: str) -> tuple[int, int, float] | None:
    in_block = False
    for line in text.splitlines():
        if not line.startswith((" ", "\t")):
            tokens = line.split()
            in_block = bool(tokens) and tokens[0] == output
            continue
        if not in_block or "*" not in line:
            continue
        tokens = line.split()
        w, sep, h = tokens[0].partition("x")
        if not sep:
            continue
        for tok in tokens[1:]:
            if "*" in tok:
                try:
                    return int(w), int(h), float(tok.replace("*", "").replace("+", ""))
                except ValueError:
                    return None
    return None


def parse_kscreen_current(output: str, text: str) -> tuple[int, int, float] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    for item in data.get("outputs", []):
        if item.get("name") != output:
            continue
        current = str(item.get("currentModeId"))
        for mode in item.get("modes", []):
            if str(mode.get("id")) == current:
                size = mode.get("size", {})
                try:
                    return (int(size["width"]), int(size["height"]),
                            float(mode["refreshRate"]))
                except (KeyError, TypeError, ValueError):
                    return None
    return None


def parse_sway_current(output: str, text: str) -> tuple[int, int, float] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    for item in data:
        if item.get("name") == output and item.get("current_mode"):
            mode = item["current_mode"]
            try:
                return int(mode["width"]), int(mode["height"]), float(mode["refresh"]) / 1000.0
            except (KeyError, TypeError, ValueError):
                return None
    return None


def parse_hyprland_current(output: str, text: str) -> tuple[int, int, float] | None:
    try:
        data = json.loads(text)
    except ValueError:
        return None
    for item in data:
        if item.get("name") == output:
            try:
                return int(item["width"]), int(item["height"]), float(item["refreshRate"])
            except (KeyError, TypeError, ValueError):
                return None
    return None


def parse_wlr_randr_current(output: str, text: str) -> tuple[int, int, float] | None:
    in_block = False
    for line in text.splitlines():
        if not line.startswith((" ", "\t")):
            tokens = line.split()
            in_block = bool(tokens) and tokens[0] == output
            continue
        if in_block and "current" in line:
            m = re.search(r"(\d+)x(\d+)\s+px,\s+([\d.]+)\s+Hz", line)
            if m:
                return int(m.group(1)), int(m.group(2)), float(m.group(3))
    return None


def current_mode(env: Environment, output: str, runner=None) -> tuple[int, int, float] | None:
    """(width, height, refresh) active on `output`, or None if unknown.

    Virtual displays sometimes report 0 Hz; such a value is rejected
    because feeding it back into the UI would break every calculation.
    """
    runner = runner or run_capture
    mode = None
    try:
        if env.session_type == "x11":
            text = runner(["xrandr", "-q"])
            if text:
                mode = parse_xrandr_current(output, text)
        elif env.session_type == "wayland":
            if env.compositor == "kwin":
                text = runner(["kscreen-doctor", "-j"])
                if text:
                    mode = parse_kscreen_current(output, text)
            elif env.compositor == "sway":
                text = runner(["swaymsg", "-t", "get_outputs"])
                if text:
                    mode = parse_sway_current(output, text)
            elif env.compositor == "hyprland":
                text = runner(["hyprctl", "monitors", "-j"])
                if text:
                    mode = parse_hyprland_current(output, text)
            elif env.is_wlroots_family:
                text = runner(["wlr-randr"])
                if text:
                    mode = parse_wlr_randr_current(output, text)
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not mode:
        return None
    width, height, refresh = mode
    if width <= 0 or height <= 0 or refresh <= 0:
        return None
    return mode


# ---------------------------------------------------------------------------
# Output listing and capability summary
# ---------------------------------------------------------------------------

def parse_xrandr_outputs(text: str) -> list[str]:
    names = []
    for line in text.splitlines():
        if " connected" in line and not line.startswith((" ", "\t")):
            tokens = line.split()
            if tokens:
                names.append(tokens[0])
    return names


def list_outputs(env: Environment, runner=None) -> list[str]:
    """Display names to show in the UI (connected first)."""
    runner = runner or run_capture
    if env.session_type == "x11":
        text = runner(["xrandr", "-q"])
        if text:
            names = parse_xrandr_outputs(text)
            if names:
                return names
    connected = [c.name for c in env.connectors if c.is_connected]
    others = [c.name for c in env.connectors if not c.is_connected]
    return connected + others


def describe_capabilities(env: Environment) -> str:
    """One paragraph describing which route works on this machine."""
    if env.session_type == "x11":
        if env.has_nvidia:
            return ("Custom modes on the NVIDIA X11 driver need relaxed "
                    "ModeValidation in xorg.conf. Click Apply Configuration, "
                    "restart X, and then Test Mode works.")
        return ("Test Mode applies the mode immediately through xrandr and "
                "reverts automatically. Apply Configuration saves it to "
                "/etc/X11/xorg.conf.d.")

    if env.session_type == "wayland":
        if env.has_nvidia:
            if env.nvidia_edid_override_ok:
                return ("The NVIDIA driver does not accept custom modes from "
                        "Wayland compositors. An EDID override is the only "
                        "route, and this setup supports it. Note: EDID "
                        "overrides currently break VRR on NVIDIA.")
            return ("The NVIDIA driver does not accept custom modes from "
                    "Wayland compositors. An EDID override needs driver 535+, "
                    "kernel 6.2+, and nvidia-drm.modeset=1. Your setup: driver "
                    f"{_fmt_version(env.nvidia_version)}, kernel "
                    f"{env.kernel_release}, modeset "
                    f"{'on' if env.nvidia_drm_modeset else 'off'}.")
        if env.compositor in ("sway", "hyprland"):
            return (f"{env.compositor} supports custom modelines natively. "
                    "See the commands in the preview.")
        if env.compositor == "kwin":
            if env.kde_custom_modes_available:
                return ("KDE Plasma supports custom modes through "
                        "kscreen-doctor. See the commands in the preview.")
            return (f"KDE Plasma {_fmt_version(env.compositor_version)} cannot "
                    "add custom modes. That needs Plasma 6.6 or newer, or an "
                    "EDID override.")
        if env.compositor == "mutter":
            return ("GNOME has no way to add custom modes. An EDID override "
                    "is the only option.")
        if env.compositor == "cosmic":
            return ("Custom modes are currently broken in COSMIC. Use an "
                    "EDID override instead.")
        if env.is_wlroots_family:
            return (f"{env.compositor} accepts simple custom modes through "
                    "wlr-randr (CVT full blanking only). Exact timings need "
                    "an EDID override.")
        return (f"Unknown compositor ({env.compositor}). An EDID override "
                "works everywhere.")

    return "Could not detect the session type."


def environment_summary(env: Environment) -> str:
    session = env.session_type.upper() if env.session_type != "unknown" else "unknown"
    compositor = env.compositor
    if env.compositor_version:
        compositor += " " + ".".join(str(x) for x in env.compositor_version[:3])
    drivers = ", ".join(env.drivers) or "unknown"
    return (f"Session: {session}   Compositor: {compositor}   GPU: {drivers}   "
            f"Kernel: {env.kernel_release}")
