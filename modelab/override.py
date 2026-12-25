"""Runtime EDID overrides through DRM debugfs.

Writing a patched EDID to::

    /sys/kernel/debug/dri/<minor>/<connector>/edid_override

and triggering a connector re-probe makes every compositor re-read the
display's mode list immediately, with no reboot.  Root is required, so
everything happens in one self-contained shell script that the GUI/CLI
can run with a single pkexec/sudo call.

Safety model: the script arms a detached root-side watchdog that
reverts the override after a timeout unless a keep-flag file has been
created.  The revert does not depend on the GUI, the calling process or
the user's session surviving.
"""

from __future__ import annotations

import os

from . import envdetect

KEEP_DIR = "/run"
DEFAULT_HOLD_SECONDS = 45


def keep_flag_path(connector: str, run_dir: str = KEEP_DIR) -> str:
    return os.path.join(run_dir, f"modelab-keep-{connector}")


def debugfs_connector_dir(card: str, connector: str, minor: int | None = None,
                          debugfs_root: str = "/sys/kernel/debug/dri") -> str:
    if minor is None:
        minor = envdetect.drm_minor(card)
    return os.path.join(debugfs_root, str(minor), connector)


def _shell_quote(text: str) -> str:
    """Single-quote a string for bash."""
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


def build_test_script(card: str, connector: str, edid_path: str,
                      hold_seconds: int = DEFAULT_HOLD_SECONDS, *,
                      minor: int | None = None,
                      debugfs_root: str = "/sys/kernel/debug/dri",
                      sysfs_root: str = "/sys/class/drm",
                      run_dir: str = KEEP_DIR) -> str:
    """Root script: apply the override, re-probe, arm dead-man revert.

    The override is reverted automatically after `hold_seconds` unless
    the keep-flag file (see :func:`keep_flag_path`) is created first.
    """
    dbg = debugfs_connector_dir(card, connector, minor, debugfs_root)
    sysfs = os.path.join(sysfs_root, f"{card}-{connector}")
    keep = keep_flag_path(connector, run_dir)
    hold = max(1, int(hold_seconds))
    q = _shell_quote
    return f"""#!/bin/bash
# modelab: runtime EDID override test for {connector}
set -u
DBG={q(dbg)}
SYSFS={q(sysfs)}
EDID={q(edid_path)}
KEEP={q(keep)}
HOLD={hold}

if [ ! -e "$DBG/edid_override" ]; then
    echo "ERROR: $DBG/edid_override not available (kernel lockdown or debugfs unmounted)" >&2
    exit 1
fi
if [ ! -s "$EDID" ]; then
    echo "ERROR: EDID file $EDID missing or empty" >&2
    exit 1
fi
rm -f "$KEEP"

reprobe() {{
    if [ -e "$DBG/trigger_hotplug" ]; then
        echo 1 > "$DBG/trigger_hotplug"
    else
        echo detect > "$SYSFS/status"
    fi
}}

if ! cat "$EDID" > "$DBG/edid_override"; then
    echo "ERROR: kernel rejected the EDID override (bad checksum?)" >&2
    exit 1
fi
reprobe
echo "override active on {connector}"

# Dead-man revert.  The "reset" write must NOT have a trailing newline
# (the kernel rejects it with EINVAL), hence printf.
WD=$(mktemp /tmp/modelab-watchdog-XXXXXX.sh)
cat > "$WD" <<WDEOF
#!/bin/bash
for i in \\$(seq $HOLD); do
    sleep 1
    if [ -f "$KEEP" ]; then
        rm -f "$KEEP" "\\$0"
        exit 0
    fi
done
printf reset > "$DBG/edid_override"
if [ -e "$DBG/trigger_hotplug" ]; then
    echo 1 > "$DBG/trigger_hotplug"
else
    echo detect > "$SYSFS/status"
fi
rm -f "\\$0"
WDEOF
chmod 700 "$WD"

# The watchdog must outlive this script, the GUI and the user session.
# Run it as a systemd transient unit (owned by PID 1) when possible, or
# in a new session with setsid.  MODELAB_WATCHDOG_SYNC=1 runs it in the
# foreground instead (used by the test suite).
if [ "${{MODELAB_WATCHDOG_SYNC:-}}" = "1" ]; then
    bash "$WD"
elif command -v systemd-run >/dev/null 2>&1; then
    systemd-run --collect --quiet --unit "modelab-watchdog-{connector}-$$" bash "$WD" \\
        || {{ setsid bash "$WD" >/dev/null 2>&1 < /dev/null & }}
else
    setsid bash "$WD" >/dev/null 2>&1 < /dev/null &
fi
echo "auto-revert armed: $HOLD seconds (keep with: touch $KEEP)"
"""


def build_keep_script(connector: str, run_dir: str = KEEP_DIR) -> str:
    """Root script: keep the active override and disarm the watchdog."""
    return f"#!/bin/bash\ntouch {_shell_quote(keep_flag_path(connector, run_dir))}\n"


def build_revert_script(card: str, connector: str, *,
                        minor: int | None = None,
                        debugfs_root: str = "/sys/kernel/debug/dri",
                        sysfs_root: str = "/sys/class/drm") -> str:
    """Root script: revert the override immediately."""
    dbg = debugfs_connector_dir(card, connector, minor, debugfs_root)
    sysfs = os.path.join(sysfs_root, f"{card}-{connector}")
    q = _shell_quote
    return f"""#!/bin/bash
set -u
# printf: the kernel rejects "reset" with a trailing newline
printf reset > {q(dbg + '/edid_override')}
if [ -e {q(dbg + '/trigger_hotplug')} ]; then
    echo 1 > {q(dbg + '/trigger_hotplug')}
else
    echo detect > {q(sysfs + '/status')}
fi
echo "override reverted on {connector}"
"""


def debugfs_available(debugfs_root: str = "/sys/kernel/debug/dri") -> bool:
    return os.path.isdir(debugfs_root)
