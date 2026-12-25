"""Helpers that talk to the display server while a mode is being tested.

Everything here is best-effort and returns ``(ok, message)`` pairs or
``None`` instead of raising when an external tool misbehaves.  The GUI
uses these for Test Mode; the CLI uses a couple of them for ``apply``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time

from .hostenv import clean_env

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _Completed:
    """Just enough of CompletedProcess for callers that only check results."""

    def __init__(self, returncode: int, stdout: str = "", stderr: str = ""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def run(cmd: list[str], timeout: float = 15.0) -> _Completed:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, env=clean_env())
        return _Completed(proc.returncode, proc.stdout or "", proc.stderr or "")
    except FileNotFoundError:
        return _Completed(127, "", f"{cmd[0]}: command not found")
    except (OSError, subprocess.SubprocessError) as exc:
        return _Completed(1, "", str(exc))


def _message(res: _Completed) -> str:
    return (res.stderr or res.stdout or "").strip()


# ---------------------------------------------------------------------------
# Kernel / sysfs
# ---------------------------------------------------------------------------

def kernel_has_mode(card: str, connector: str, width: int, height: int,
                    sysfs: str = "/sys/class/drm") -> bool:
    """True once the kernel lists this resolution for the connector."""
    try:
        with open(os.path.join(sysfs, f"{card}-{connector}", "modes")) as f:
            return f"{width}x{height}" in f.read().split()
    except OSError:
        return False


def wait_for_mode(card: str, connector: str, width: int, height: int,
                  timeout: float = 6.0) -> bool:
    """Poll until a re-probed connector offers the new resolution."""
    deadline = time.monotonic() + timeout
    while True:
        if kernel_has_mode(card, connector, width, height):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


# ---------------------------------------------------------------------------
# Switching to a mode on whatever is running
# ---------------------------------------------------------------------------

def set_mode(env, output: str, width: int, height: int,
             refresh: float) -> tuple[bool, str]:
    """Ask the active display server to switch `output` to a mode."""
    if env.session_type == "x11":
        res = run(["xrandr", "--output", output, "--mode", f"{width}x{height}",
                   "--rate", f"{refresh:g}"])
        return res.returncode == 0, _message(res)

    if env.compositor == "kwin":
        return kwin_set_mode_by_rate(output, width, height, refresh)

    if env.compositor == "sway":
        return sway_set_mode(output, width, height, refresh)

    if env.compositor == "hyprland":
        return hyprland_set_mode(output, width, height, refresh)

    if env.compositor == "mutter":
        return gnome_set_mode(env, output, width, height, refresh)

    if env.is_wlroots_family:
        res = run(["wlr-randr", "--output", output, "--mode",
                   f"{width}x{height}@{refresh:g}Hz"])
        return res.returncode == 0, _message(res)

    return False, f"no way to change the mode on {env.compositor}"


def switch_to_mode_id(env, output: str, width: int, height: int,
                      refresh: float, mode_id: str | None = None
                      ) -> tuple[bool, str]:
    """Select a mode that was just added; KWin needs its numeric id."""
    if env.compositor == "kwin" and env.session_type == "wayland":
        if mode_id:
            return kwin_set_mode(output, mode_id)
        return kwin_set_mode_by_rate(output, width, height, refresh)
    return set_mode(env, output, width, height, refresh)


# -- GNOME / gdctl ------------------------------------------------------------

def gnome_set_mode(env, output: str, width: int, height: int,
                   refresh: float) -> tuple[bool, str]:
    """GNOME, through gdctl (GNOME 48+).

    gdctl replaces the whole monitor layout, so with more than one
    display connected this is refused rather than rearranging the others.
    """
    connected = env.connected_connectors()
    if len(connected) > 1:
        return False, ("gdctl rewrites the whole monitor layout, so ModeLab "
                       "will not switch modes automatically with more than "
                       "one display connected. The mode has been added -- "
                       "select it in Settings > Displays.")
    res = run(["gdctl", "set", "--logical-monitor", "--primary",
               "--monitor", output, "--mode",
               f"{width}x{height}@{refresh:.3f}"])
    if res.returncode == 0:
        return True, ""
    if "not found" in _message(res).lower():
        return False, ("gdctl is not available (it ships with GNOME 48 and "
                       "later). The mode has been added -- select it in "
                       "Settings > Displays.")
    return False, _message(res)


# -- KDE / kscreen-doctor ----------------------------------------------------

def kwin_state(output: str) -> tuple[str, set[str]] | None:
    """(current_mode_id, all_mode_ids) for `output`, or None."""
    res = run(["kscreen-doctor", "-j"])
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return None
    for item in data.get("outputs", []):
        if item.get("name") == output:
            ids = {str(m.get("id")) for m in item.get("modes", [])}
            return str(item.get("currentModeId")), ids
    return None


def kwin_mode_for_rate(output: str, width: int, height: int,
                       refresh: float) -> str | None:
    """Id of the mode closest to width x height @ refresh."""
    res = run(["kscreen-doctor", "-j"])
    if res.returncode != 0:
        return None
    try:
        data = json.loads(res.stdout)
    except ValueError:
        return None
    best: tuple[float, str] | None = None
    for item in data.get("outputs", []):
        if item.get("name") != output:
            continue
        for mode in item.get("modes", []):
            size = mode.get("size", {})
            try:
                mw, mh = int(size["width"]), int(size["height"])
                rate = float(mode["refreshRate"])
            except (KeyError, TypeError, ValueError):
                continue
            if (mw, mh) != (width, height):
                continue
            score = abs(rate - refresh)
            if score <= 0.75 and (best is None or score < best[0]):
                best = (score, str(mode.get("id")))
    return best[1] if best else None


def kwin_set_mode(output: str, mode_id: str) -> tuple[bool, str]:
    res = run(["kscreen-doctor", f"output.{output}.mode.{mode_id}"])
    return res.returncode == 0, _message(res)


def kwin_set_mode_by_rate(output: str, width: int, height: int,
                          refresh: float) -> tuple[bool, str]:
    mode_id = kwin_mode_for_rate(output, width, height, refresh)
    if not mode_id:
        return False, (f"no {width}x{height} mode near {refresh:g} Hz is "
                       f"available on {output}")
    return kwin_set_mode(output, mode_id)


def kwin_add_custom_mode(output: str, width: int, height: int, refresh: float,
                         reduced: bool = True) -> tuple[str | None, str]:
    """Add a custom mode in KWin; returns (new_mode_id, error)."""
    state = kwin_state(output)
    if not state:
        return None, "could not read the display configuration"
    _, before = state

    mhz = int(round(refresh * 1000))
    blanking = "reduced" if reduced else "full"
    res = run(["kscreen-doctor",
               f"output.{output}.addCustomMode.{width}.{height}.{mhz}.{blanking}"])
    if res.returncode != 0:
        return None, _message(res) or "kscreen-doctor failed"

    state = kwin_state(output)
    if not state:
        return None, "could not re-read the display configuration"
    _, after = state
    added = after - before
    if len(added) == 1:
        return added.pop(), ""
    if not added:
        return None, ("the compositor did not add a new mode (an identical "
                      "mode may already exist)")
    return None, ("the compositor added more than one mode; refusing to "
                  "guess which one is new")


def kwin_remove_custom_mode(output: str, width: int, height: int,
                            mode_id: str | None = None) -> bool:
    """Remove a custom mode from KWin.

    When `mode_id` is given it is removed directly; otherwise the first
    custom mode with the requested resolution is looked up and removed.
    """
    if mode_id:
        res = run(["kscreen-doctor",
                   f"output.{output}.removeCustomMode.{mode_id}"])
        return res.returncode == 0
    res = run(["kscreen-doctor", "-o"])
    if res.returncode != 0:
        return False
    text = _ANSI_RE.sub("", res.stdout)
    in_output = False
    in_custom = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("Output:"):
            parts = s.split()
            in_output = len(parts) > 2 and parts[2] == output
            in_custom = False
            continue
        if in_output and s.startswith("Custom modes"):
            # kscreen-doctor prints the entries either on the same line
            # as the heading or on following lines, depending on the
            # version; handle both.
            rest = s.split(":", 1)[1].strip() if ":" in s else ""
            in_custom = "None" not in rest
            if not in_custom or not rest:
                continue
            s = rest
        if in_output and in_custom:
            matches = list(re.finditer(r"(\d+):\s*(\d+)x(\d+)@", s))
            if not matches:
                in_custom = False
                continue
            for m in matches:
                if (int(m.group(2)) == width
                        and int(m.group(3)) == height):
                    rm = run(["kscreen-doctor",
                              f"output.{output}.removeCustomMode.{m.group(1)}"])
                    return rm.returncode == 0
    return False


# -- sway ---------------------------------------------------------------------

def sway_apply_modeline(output: str, timing: str) -> tuple[bool, str]:
    res = run(["swaymsg", f"output {output} modeline {timing}"])
    return res.returncode == 0, _message(res)


def sway_set_mode(output: str, width: int, height: int,
                  refresh: float) -> tuple[bool, str]:
    res = run(["swaymsg", f"output {output} mode {width}x{height}@{refresh:g}Hz"])
    return res.returncode == 0, _message(res)


# -- Hyprland -----------------------------------------------------------------
#
# Hyprland 0.55+ can be configured in Lua (hyprland.lua).  A session
# started from a Lua config rejects `hyprctl keyword` (on stdout, with
# exit status 0) and wants `hyprctl eval 'hl.monitor({...})'` instead.

def hyprland_lua_config(home: str | None = None) -> bool:
    home = home or os.path.expanduser("~")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(home, ".config")
    return os.path.exists(os.path.join(base, "hypr", "hyprland.lua"))


def hyprland_layout(output: str) -> tuple[str, float]:
    """(position, scale) of `output`, so a mode change does not move it."""
    res = run(["hyprctl", "monitors", "-j"])
    if res.returncode == 0:
        try:
            for item in json.loads(res.stdout):
                if item.get("name") == output:
                    pos = f"{int(item.get('x', 0))}x{int(item.get('y', 0))}"
                    try:
                        scale = float(item.get("scale", 1))
                    except (TypeError, ValueError):
                        scale = 1.0
                    return pos, scale
        except (ValueError, TypeError):
            pass
    return "auto", 1.0


def _lua_quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


def hyprland_lua_monitor(output: str, mode: str, position: str = "auto",
                         scale: float = 1.0) -> str:
    """The ``hl.monitor({...})`` call for a Lua config / hyprctl eval."""
    return (f"hl.monitor({{ output = {_lua_quote(output)}, "
            f"mode = {_lua_quote(mode)}, position = {_lua_quote(position)}, "
            f"scale = {scale:g} }})")


def _hyprland_rejects_keyword(text: str) -> bool:
    low = (text or "").lower()
    return "non-legacy" in low or ("keyword" in low and "eval" in low)


def _hyprland_ok(res: _Completed) -> bool:
    return res.returncode == 0 and res.stdout.strip().lower() == "ok"


def hyprland_monitor(output: str, mode: str) -> tuple[bool, str]:
    """Apply a monitor rule with `mode`, keeping position and scale."""
    position, scale = hyprland_layout(output)
    rule = f"{output}, {mode}, {position}, {scale:g}"
    res = run(["hyprctl", "keyword", "monitor", rule])
    if _hyprland_ok(res):
        return True, ""
    if _hyprland_rejects_keyword(res.stdout) or _hyprland_rejects_keyword(res.stderr):
        res = run(["hyprctl", "eval",
                   hyprland_lua_monitor(output, mode, position, scale)])
        if _hyprland_ok(res):
            return True, ""
    return False, _message(res)


def hyprland_apply_modeline(output: str, timing: str) -> tuple[bool, str]:
    return hyprland_monitor(output, f"modeline {timing}")


def hyprland_set_mode(output: str, width: int, height: int,
                      refresh: float) -> tuple[bool, str]:
    return hyprland_monitor(output, f"{width}x{height}@{refresh:g}")


# ---------------------------------------------------------------------------
# X11 / xrandr helpers (used by Test Mode)
# ---------------------------------------------------------------------------

def xrandr(*args: str) -> _Completed:
    return run(["xrandr", *args])


def xrandr_current_mode(output: str) -> tuple[str, str] | None:
    """(mode_name, rate) currently active on `output`, or None."""
    res = xrandr("-q")
    if res.returncode != 0:
        return None
    in_block = False
    for line in res.stdout.splitlines():
        if not line.startswith((" ", "\t")):
            tokens = line.split()
            in_block = bool(tokens) and tokens[0] == output
            continue
        if in_block and "*" in line:
            tokens = line.split()
            if not tokens:
                continue
            mode = tokens[0]
            for token in tokens[1:]:
                if "*" in token:
                    return mode, token.replace("*", "").replace("+", "")
    return None


def xrandr_output_exists(output: str) -> str | None:
    """Error text if `output` is not a connected xrandr output, else None."""
    res = xrandr("-q")
    if res.returncode != 0:
        return _message(res) or "xrandr failed"
    for line in res.stdout.splitlines():
        if not line.startswith((" ", "\t")) and " connected" in line:
            if line.split()[0] == output:
                return None
    return f"{output} is not a connected output"
