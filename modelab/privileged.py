"""Running privileged helper scripts.

Tries, in order: already root, passwordless sudo, pkexec (the graphical
authentication prompt a desktop normally provides), and finally asks the
caller for a password and feeds it to ``sudo -S``.  The password prompt
is a callback so this module stays independent of any UI toolkit.

Callers get a :class:`Result` that distinguishes "the user cancelled
authentication" from "the command failed".
"""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess

from .hostenv import clean_env

SUDO_ATTEMPTS = 3

_NO_AGENT_MARKERS = (
    "no authentication agent",
    "cannot open display",
    "polkit-agent-helper",
)
_DISMISSED_MARKERS = (
    "request dismissed",
    "not authorized",
    "authentication failed",
)


class Result:
    def __init__(self, ok: bool, message: str = "", cancelled: bool = False,
                 output: str = ""):
        self.ok = bool(ok)
        self.message = message
        self.cancelled = cancelled
        self.output = output

    def __bool__(self) -> bool:
        return self.ok

    def __iter__(self):
        """Allows ``ok, message = run_as_root(...)``."""
        return iter((self.ok, self.message))

    def __repr__(self) -> str:
        return (f"Result(ok={self.ok!r}, cancelled={self.cancelled!r}, "
                f"message={self.message!r})")


def _run(argv: list[str], stdin_text: str | None = None):
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              input=stdin_text, env=clean_env())
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except OSError as exc:
        return 127, "", str(exc)


def have_root() -> bool:
    return os.geteuid() == 0


def passwordless_sudo() -> bool:
    if not shutil.which("sudo"):
        return False
    rc, _, _ = _run(["sudo", "-n", "true"])
    return rc == 0


def run_as_root(argv: list[str], ask_password=None,
                allow_pkexec: bool = True) -> Result:
    """Run `argv` as root.

    `ask_password` is called as ``ask_password(prompt, retry) -> str|None``
    only when the automatic routes are unavailable; returning None cancels.
    """
    if have_root():
        rc, out, err = _run(argv)
        return Result(rc == 0, (out if rc == 0 else (err or out)).strip(),
                      output=out)

    if passwordless_sudo():
        rc, out, err = _run(["sudo", "-n"] + argv)
        return Result(rc == 0, (out if rc == 0 else (err or out)).strip(),
                      output=out)

    if allow_pkexec and shutil.which("pkexec"):
        rc, out, err = _run(["pkexec"] + argv)
        if rc == 0:
            return Result(True, out.strip(), output=out)
        low = (err or "").lower()
        if any(marker in low for marker in _NO_AGENT_MARKERS):
            pass                                    # fall through and ask
        elif rc == 126 or any(marker in low for marker in _DISMISSED_MARKERS):
            return Result(False, "Authentication was cancelled.",
                          cancelled=True)
        elif rc != 127:
            return Result(False, (err or out).strip())
        # rc == 127: pkexec is not usable here; fall through to sudo.

    if ask_password is None:
        return Result(False,
                      "Could not get root access: no authentication agent is "
                      "available. Run this from a desktop session, or as root.")
    if not shutil.which("sudo"):
        return Result(False, "Could not get root access: sudo is not "
                             "installed and no authentication agent is "
                             "available.")

    for attempt in range(SUDO_ATTEMPTS):
        password = ask_password(
            "Administrator access is required to change display settings.",
            attempt > 0)
        if password is None:
            return Result(False, "Authentication was cancelled.", cancelled=True)
        rc, out, err = _run(["sudo", "-S", "-p", ""] + argv,
                            stdin_text=password + "\n")
        password = None
        if rc == 0:
            return Result(True, out.strip(), output=out)
        low = (err or "").lower()
        if "incorrect password" in low or "sorry, try again" in low:
            continue
        return Result(False, (err or out).strip())

    return Result(False, "Authentication failed.")


def ask_password_terminal(prompt: str, retry: bool = False) -> str | None:
    """Default stdin password prompt for the command line interface."""
    try:
        suffix = " (incorrect password, try again)" if retry else ""
        return getpass.getpass(f"{prompt}{suffix}\nPassword: ")
    except (EOFError, KeyboardInterrupt):
        return None
