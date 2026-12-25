"""Safe environment for running system tools.

When ModeLab runs from a bundled Python (an AppImage, a virtualenv with
its own libraries, ...), PYTHONHOME / PYTHONPATH / LD_LIBRARY_PATH may
point into the bundle.  Passing those to system tools such as xrandr,
kscreen-doctor, systemctl or pkexec can make them load the wrong
libraries.  ``clean_env()`` restores what the user had before the
bundle started.
"""

from __future__ import annotations

import os

_SAVED_PREFIX = "MODELAB_SAVED_"
_BUNDLE_VARS = ("PYTHONHOME", "PYTHONPATH", "LD_LIBRARY_PATH",
                "TCL_LIBRARY", "TK_LIBRARY", "TKPATH")


def in_bundle(env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    return bool(env.get("APPDIR") or env.get("APPIMAGE")
                or env.get(_SAVED_PREFIX + "MARKER"))


def clean_env(base: dict | None = None) -> dict:
    """A copy of the environment that is safe for system tools."""
    env = dict(os.environ if base is None else base)
    if not in_bundle(env):
        return env

    for name in _BUNDLE_VARS:
        saved = env.pop(_SAVED_PREFIX + name, None)
        if saved:
            env[name] = saved
        else:
            env.pop(name, None)

    appdir = env.get("APPDIR")
    if appdir:
        parts = [p for p in env.get("PATH", "").split(os.pathsep)
                 if p and not p.startswith(appdir)]
        env["PATH"] = os.pathsep.join(parts) or "/usr/bin:/bin"

    for key in list(env):
        if key.startswith(_SAVED_PREFIX):
            del env[key]
    return env
