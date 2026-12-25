"""Persistent EDID overrides.

The patched EDID is installed under ``/var/lib/modelab/firmware/edid/``
(not ``/usr/lib/firmware``, so it also works on immutable distros where
``/usr`` is read-only).  Two ways to make the kernel load it at boot are
supported:

``systemd`` (default)
    A oneshot boot service writes the override into the DRM module's
    ``edid_firmware`` parameter and re-probes the connector.  The unit
    runs before the display manager, so the desktop enumerates the
    display once, with the patched mode list.  Nothing in the boot chain
    is modified: if the service fails, the display behaves exactly as
    before.

``cmdline`` (for the boot console / login screen)
    ``drm.edid_firmware=...`` is added to the kernel command line and
    the EDID file is added to the initramfs.  This is the only way to
    have the mode present on the very first probe, before userspace
    exists, but it edits the boot configuration -- so a bad EDID means
    recovering through the bootloader menu.

All files are namespaced (``modelab-*`` and a marker comment), so
uninstalling removes exactly what was added.  The managed parameter
value is rebuilt from the installed files on every change, so several
displays can be overridden at once.
"""

from __future__ import annotations

import glob
import os
import re
from dataclasses import dataclass

FILE_PREFIX = "modelab-"
MARKER = "# modelab: managed line, removed automatically on uninstall"
SERVICE_NAME = "modelab-edid.service"

METHOD_SYSTEMD = "systemd"
METHOD_CMDLINE = "cmdline"

# Environment settings read by the boot helper (via /etc/default/modelab).
SETTLE_VAR = "MODELAB_SETTLE_DELAY"
PROBE_WAIT_VAR = "MODELAB_PROBE_WAIT"


@dataclass(frozen=True)
class Layout:
    """Where everything lives.

    The defaults are the real system paths.  The test-suite builds a
    Layout rooted in a temporary directory to exercise the generated
    scripts end-to-end without touching the host.
    """

    fs_root: str = ""
    sys_root: str = "/sys"
    proc_root: str = "/proc"

    def fs(self, absolute: str) -> str:
        if not self.fs_root:
            return absolute
        return self.fs_root.rstrip("/") + absolute

    def sys(self, relative: str) -> str:
        return os.path.join(self.sys_root, relative.lstrip("/"))

    # -- filesystem paths --------------------------------------------------

    @property
    def firmware_search_path(self) -> str:
        return self.fs("/var/lib/modelab/firmware")

    @property
    def firmware_dir(self) -> str:
        return self.firmware_search_path + "/edid"

    @property
    def unit_path(self) -> str:
        return self.fs(f"/etc/systemd/system/{SERVICE_NAME}")

    @property
    def helper_path(self) -> str:
        return self.fs("/var/lib/modelab/apply-edid.sh")

    @property
    def settings_path(self) -> str:
        return self.fs("/etc/default/modelab")

    @property
    def limine_default(self) -> str:
        return self.fs("/etc/default/limine")

    @property
    def grub_default(self) -> str:
        return self.fs("/etc/default/grub")

    @property
    def grub_cfg(self) -> str:
        return self.fs("/boot/grub/grub.cfg")

    @property
    def grub2_cfg(self) -> str:
        return self.fs("/boot/grub2/grub.cfg")

    @property
    def kernel_cmdline(self) -> str:
        return self.fs("/etc/kernel/cmdline")

    @property
    def boot_entry_dirs(self) -> tuple[str, ...]:
        return (self.fs("/boot/loader/entries"), self.fs("/efi/loader/entries"))

    @property
    def mkinitcpio_conf(self) -> str:
        return self.fs("/etc/mkinitcpio.conf")

    @property
    def mkinitcpio_dropin(self) -> str:
        return self.fs("/etc/mkinitcpio.conf.d/99-modelab.conf")

    @property
    def dracut_dropin(self) -> str:
        return self.fs("/etc/dracut.conf.d/99-modelab.conf")

    @property
    def initramfs_hook(self) -> str:
        return self.fs("/etc/initramfs-tools/hooks/modelab")

    @property
    def cmdline_file(self) -> str:
        return self.fs("/proc/cmdline")

    # -- sysfs paths -------------------------------------------------------

    @property
    def firmware_class_param(self) -> str:
        return self.sys("/module/firmware_class/parameters/path")

    @property
    def drm_edid_firmware_param(self) -> str:
        return self.sys("/module/drm/parameters/edid_firmware")

    @property
    def drm_sysfs(self) -> str:
        return self.sys("/class/drm")

    @property
    def debugfs_dri(self) -> str:
        return self.sys("/kernel/debug/dri")

    # -- convenience -------------------------------------------------------

    def firmware_path(self, connector: str) -> str:
        return os.path.join(self.firmware_dir, f"{FILE_PREFIX}{connector}.bin")

    @staticmethod
    def firmware_rel(connector: str) -> str:
        return f"edid/{FILE_PREFIX}{connector}.bin"


LAYOUT = Layout()

# Module-level shortcuts for the default (real system) layout.
FIRMWARE_SEARCH_PATH = LAYOUT.firmware_search_path
FIRMWARE_DIR = LAYOUT.firmware_dir
SYSTEMD_UNIT = LAYOUT.unit_path
SYSTEMD_HELPER = LAYOUT.helper_path
SETTINGS_PATH = LAYOUT.settings_path


def firmware_path(connector: str) -> str:
    return LAYOUT.firmware_path(connector)


def firmware_rel(connector: str) -> str:
    return LAYOUT.firmware_rel(connector)


# ---------------------------------------------------------------------------
# Inspection
# ---------------------------------------------------------------------------

def installed_connectors(layout: Layout = LAYOUT) -> list[str]:
    """Connector names that currently have a ModeLab EDID installed."""
    names = []
    for path in sorted(glob.glob(os.path.join(layout.firmware_dir,
                                              f"{FILE_PREFIX}*.bin"))):
        base = os.path.basename(path)
        names.append(base[len(FILE_PREFIX):-len(".bin")])
    return names


def active_on_cmdline(layout: Layout = LAYOUT) -> str:
    """The drm.edid_firmware value on the running kernel command line."""
    try:
        with open(layout.cmdline_file) as f:
            cmdline = f.read()
    except OSError:
        try:
            with open("/proc/cmdline") as f:
                cmdline = f.read()
        except OSError:
            return ""
    m = re.search(r"drm\.edid_firmware=(\S+)", cmdline)
    return m.group(1) if m else ""


def detect_bootloader(layout: Layout = LAYOUT) -> tuple[str, str]:
    """('limine'|'grub'|'systemd-boot-uki'|'systemd-boot'|'unknown', path)."""
    if os.path.exists(layout.limine_default):
        return "limine", layout.limine_default
    if os.path.exists(layout.grub_default):
        return "grub", layout.grub_default
    if os.path.exists(layout.kernel_cmdline):
        return "systemd-boot-uki", layout.kernel_cmdline
    for directory in layout.boot_entry_dirs:
        if os.path.isdir(directory):
            return "systemd-boot", directory
    return "unknown", ""


def detect_initramfs(layout: Layout = LAYOUT) -> tuple[str, str]:
    """('mkinitcpio'|'dracut'|'initramfs-tools'|'none', config path)."""
    if os.path.exists(layout.mkinitcpio_conf):
        return "mkinitcpio", layout.mkinitcpio_dropin
    if os.path.isdir(layout.fs("/etc/dracut.conf.d")) \
            or os.path.exists(layout.fs("/usr/bin/dracut")):
        return "dracut", layout.dracut_dropin
    if os.path.isdir(layout.fs("/etc/initramfs-tools")):
        return "initramfs-tools", layout.initramfs_hook
    return "none", ""


def installed_method(layout: Layout = LAYOUT) -> str | None:
    """Which persistence method is currently installed, or None."""
    if os.path.exists(layout.unit_path):
        return METHOD_SYSTEMD
    for path in (layout.limine_default, layout.grub_default):
        try:
            with open(path) as f:
                if MARKER in f.read():
                    return METHOD_CMDLINE
        except OSError:
            pass
    try:
        with open(layout.kernel_cmdline) as f:
            if f"edid/{FILE_PREFIX}" in f.read():
                return METHOD_CMDLINE
    except OSError:
        pass
    for directory in layout.boot_entry_dirs:
        if glob.glob(os.path.join(directory, "*.modelab-backup")):
            return METHOD_CMDLINE
    return None


def describe_install_plan(connector: str, method: str = METHOD_SYSTEMD,
                          layout: Layout = LAYOUT) -> list[str]:
    """Human-readable list of what installing will change."""
    steps = [f"Install the EDID to {layout.firmware_path(connector)}"]
    if method == METHOD_SYSTEMD:
        steps += [
            f"Install a boot service ({layout.unit_path}) that adds the mode "
            "to the display's list before the desktop starts",
            "Add the mode to the display's list now",
            "Your resolution is not changed -- the mode just becomes available "
            "to select; nothing in the boot path is changed",
        ]
        return steps

    boot, detail = detect_bootloader(layout)
    initrd, _ = detect_initramfs(layout)
    if boot == "unknown":
        steps.append("Kernel command line: no supported bootloader found; you "
                     "will have to add the parameter yourself")
    else:
        steps.append(f"Add drm.edid_firmware to the kernel command line "
                     f"({boot}, {detail})")
    if initrd == "none":
        steps.append("Initramfs: no supported tool found, skipping")
    else:
        steps.append(f"Add the file to the initramfs ({initrd}) and rebuild it")
    return steps


# ---------------------------------------------------------------------------
# Boot service and helper text (also shown in the configuration preview)
# ---------------------------------------------------------------------------

def systemd_unit_text(layout: Layout = LAYOUT) -> str:
    return (
        "[Unit]\n"
        "Description=ModeLab custom display modes\n"
        "After=local-fs.target systemd-modules-load.service\n"
        "Before=display-manager.service graphical.target\n"
        f"ConditionPathExists={layout.helper_path}\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"EnvironmentFile=-{layout.settings_path}\n"
        "RemainAfterExit=yes\n"
        f"ExecStart={layout.helper_path}\n"
        "\n"
        "[Install]\n"
        "WantedBy=graphical.target\n"
    )


def systemd_helper_text(layout: Layout = LAYOUT) -> str:
    """The helper run by the boot service (and by install to apply now)."""
    return f"""#!/bin/bash
# Managed by ModeLab.  Applies the installed EDID overrides, then
# re-probes the connectors so the new mode lists are in place before the
# desktop starts.
set -u
FWDIR='{layout.firmware_dir}'
PREFIX='{FILE_PREFIX}'
SEARCHPATH='{layout.firmware_search_path}'
SYS_FWCLASS='{layout.firmware_class_param}'
SYS_EDIDFW='{layout.drm_edid_firmware_param}'
SYS_DRM='{layout.drm_sysfs}'
DEBUGFS_DRI='{layout.debugfs_dri}'

value=""
for f in "$FWDIR/$PREFIX"*.bin; do
    [ -e "$f" ] || continue
    base=$(basename "$f")
    conn=${{base#"$PREFIX"}}
    conn=${{conn%.bin}}
    [ -n "$value" ] && value="$value,"
    value="$value$conn:edid/$base"
done
[ -n "$value" ] || exit 0

# Wait for udev and for the GPU driver to finish probing the connectors.
# Both waits can be tuned in /etc/default/modelab.
if command -v udevadm >/dev/null 2>&1; then
    udevadm settle --timeout=10 || true
fi
for f in "$FWDIR/$PREFIX"*.bin; do
    [ -e "$f" ] || continue
    base=$(basename "$f")
    conn=${{base#"$PREFIX"}}
    conn=${{conn%.bin}}
    i=0
    while [ "$i" -lt "${{{PROBE_WAIT_VAR}:-150}}" ]; do
        ready=0
        for path in "$SYS_DRM"/card*-"$conn"; do
            [ -e "$path/status" ] || continue
            case "$(cat "$path/status" 2>/dev/null)" in
                connected|disconnected) ready=1 ;;
            esac
        done
        [ "$ready" = 1 ] && break
        i=$((i + 1))
        sleep 0.1
    done
done
sleep "${{{SETTLE_VAR}:-1}}"

# Point the firmware loader at our writable directory (works where /usr
# is read-only), then apply the overrides.
printf '%s' "$SEARCHPATH" > "$SYS_FWCLASS"
echo "$value" > "$SYS_EDIDFW"

# Re-probe: the driver may have detected these connectors with the
# original EDID before the real root filesystem was mounted.
for f in "$FWDIR/$PREFIX"*.bin; do
    [ -e "$f" ] || continue
    base=$(basename "$f")
    conn=${{base#"$PREFIX"}}
    conn=${{conn%.bin}}
    for path in "$SYS_DRM"/card*-"$conn"; do
        [ -e "$path/status" ] || continue
        name=$(basename "$path")
        card=${{name%%-*}}
        minor=$(cut -d: -f2 "$SYS_DRM/$card/dev" 2>/dev/null || true)
        if [ -n "$minor" ] && [ -e "$DEBUGFS_DRI/$minor/$conn/trigger_hotplug" ]; then
            echo 1 > "$DEBUGFS_DRI/$minor/$conn/trigger_hotplug" || true
        else
            echo detect > "$path/status" || true
        fi
    done
done
"""


def _initramfs_hook_text(layout: Layout) -> str:
    fwdir = layout.firmware_dir
    return (
        "#!/bin/sh\n"
        "# Managed by ModeLab\n"
        '[ "$1" = prereqs ] && { echo; exit 0; }\n'
        ". /usr/share/initramfs-tools/hook-functions\n"
        f'mkdir -p "${{DESTDIR}}{fwdir}" "${{DESTDIR}}/lib/firmware/edid"\n'
        f'for f in {fwdir}/{FILE_PREFIX}*.bin; do\n'
        '    [ -e "$f" ] || continue\n'
        f'    cp "$f" "${{DESTDIR}}{fwdir}/"\n'
        '    cp "$f" "${DESTDIR}/lib/firmware/edid/"\n'
        "done\n"
    )


def _q(text: str) -> str:
    """Single-quote for bash."""
    return "'" + str(text).replace("'", "'\"'\"'") + "'"


# ---------------------------------------------------------------------------
# Script generation
# ---------------------------------------------------------------------------

def _preamble(layout: Layout) -> str:
    entry_dirs = " ".join(_q(d) for d in layout.boot_entry_dirs)
    return f"""
FWDIR={_q(layout.firmware_dir)}
SEARCHPATH={_q(layout.firmware_search_path)}
PREFIX={_q(FILE_PREFIX)}
UNIT={_q(layout.unit_path)}
HELPER={_q(layout.helper_path)}
SETTINGS={_q(layout.settings_path)}
SYS_FWCLASS={_q(layout.firmware_class_param)}
SYS_EDIDFW={_q(layout.drm_edid_firmware_param)}
SYS_DRM={_q(layout.drm_sysfs)}
DEBUGFS_DRI={_q(layout.debugfs_dri)}
GRUB_DEFAULT={_q(layout.grub_default)}
GRUB_CFG={_q(layout.grub_cfg)}
GRUB2_CFG={_q(layout.grub2_cfg)}
LIMINE_DEFAULT={_q(layout.limine_default)}
KERNEL_CMDLINE={_q(layout.kernel_cmdline)}
BOOT_ENTRY_DIRS=({entry_dirs})
MKINITCPIO_CONF={_q(layout.mkinitcpio_conf)}
MKINITCPIO_DROPIN={_q(layout.mkinitcpio_dropin)}
DRACUT_DROPIN={_q(layout.dracut_dropin)}
INITRAMFS_HOOK={_q(layout.initramfs_hook)}
MARKER={_q(MARKER)}
SERVICE_NAME={_q(SERVICE_NAME)}

cru_value() {{
    # "CONN:edid/file.bin,CONN2:..." built from the installed files.
    local parts="" f base conn
    for f in "$FWDIR/$PREFIX"*.bin; do
        [ -e "$f" ] || continue
        base=$(basename "$f")
        conn=${{base#"$PREFIX"}}
        conn=${{conn%.bin}}
        if [ -n "$parts" ]; then parts="$parts,"; fi
        parts="$parts$conn:edid/$base"
    done
    printf '%s' "$parts"
}}

cru_param() {{
    local v
    v=$(cru_value)
    if [ -n "$v" ]; then
        printf 'firmware_class.path=%s drm.edid_firmware=%s' "$SEARCHPATH" "$v"
    fi
}}
"""


def _systemd_snippet(layout: Layout) -> str:
    helper = systemd_helper_text(layout)
    unit = systemd_unit_text(layout)
    return f"""
write_helper() {{
    mkdir -p "$(dirname "$HELPER")"
    cat > "$HELPER" <<'HELPEREOF'
{helper}HELPEREOF
    chmod 755 "$HELPER"
}}

write_unit() {{
    mkdir -p "$(dirname "$UNIT")"
    cat > "$UNIT" <<'UNITEOF'
{unit}UNITEOF
}}

update_systemd() {{
    if [ -z "$(cru_value)" ]; then
        if [ -f "$UNIT" ]; then
            systemctl disable --quiet "$SERVICE_NAME" 2>/dev/null || true
            rm -f "$UNIT"
            systemctl daemon-reload 2>/dev/null || true
            echo "boot service: removed"
        fi
        if [ -f "$HELPER" ]; then
            rm -f "$HELPER"
            rmdir "$(dirname "$HELPER")" 2>/dev/null || true
        fi
        return 0
    fi

    write_helper
    write_unit
    systemctl daemon-reload 2>/dev/null || true
    systemctl enable --quiet "$SERVICE_NAME" 2>/dev/null || true
    echo "boot service: installed and enabled"
}}

apply_now() {{
    if [ -x "$HELPER" ]; then
        "$HELPER" && echo "override applied to the running system"
    fi
}}

clear_now() {{
    printf '\\n' > "$SYS_EDIDFW" 2>/dev/null || true
    local path name card conn minor
    for path in "$SYS_DRM"/card*-*; do
        [ -e "$path/status" ] || continue
        name=$(basename "$path")
        case "$name" in *-Writeback-*) continue ;; esac
        card=${{name%%-*}}
        conn=${{name#*-}}
        minor=$(cut -d: -f2 "$SYS_DRM/$card/dev" 2>/dev/null || true)
        if [ -n "$minor" ] && [ -e "$DEBUGFS_DRI/$minor/$conn/trigger_hotplug" ]; then
            echo 1 > "$DEBUGFS_DRI/$minor/$conn/trigger_hotplug" 2>/dev/null || true
        fi
    done
}}
"""


def _bootloader_snippet() -> str:
    return r"""
strip_managed_lines() {
    # Remove our marker comment and any managed cmdline line (matched by
    # the parameters it carries, whatever the leading variable name).
    local file="$1" tmp="$1.modelab-tmp"
    [ -f "$file" ] || return 0
    grep -v -F "$MARKER" "$file" \
        | grep -vE '^(KERNEL_CMDLINE\[default\]\+=|GRUB_CMDLINE_LINUX_DEFAULT=).*(firmware_class\.path=|drm\.edid_firmware=)' \
        > "$tmp" || true
    mv "$tmp" "$file"
}

update_bootloader() {
    local param d entry found
    param=$(cru_param)

    if [ -f "$LIMINE_DEFAULT" ]; then
        cp -n "$LIMINE_DEFAULT" "$LIMINE_DEFAULT.modelab-backup" 2>/dev/null || true
        strip_managed_lines "$LIMINE_DEFAULT"
        if [ -n "$param" ]; then
            printf '%s\n%s\n' "$MARKER" "KERNEL_CMDLINE[default]+=\" $param\"" >> "$LIMINE_DEFAULT"
        fi
        if command -v limine-update >/dev/null 2>&1; then limine-update; fi
        echo "bootloader: limine updated"

    elif [ -f "$GRUB_DEFAULT" ]; then
        cp -n "$GRUB_DEFAULT" "$GRUB_DEFAULT.modelab-backup" 2>/dev/null || true
        strip_managed_lines "$GRUB_DEFAULT"
        if [ -n "$param" ]; then
            printf '%s\n%s\n' "$MARKER" "GRUB_CMDLINE_LINUX_DEFAULT=\"\$GRUB_CMDLINE_LINUX_DEFAULT $param\"" >> "$GRUB_DEFAULT"
        fi
        if command -v grub-mkconfig >/dev/null 2>&1; then
            grub-mkconfig -o "$GRUB_CFG"
        elif command -v grub2-mkconfig >/dev/null 2>&1; then
            grub2-mkconfig -o "$GRUB2_CFG"
        fi
        echo "bootloader: grub updated"

    elif [ -f "$KERNEL_CMDLINE" ]; then
        cp -n "$KERNEL_CMDLINE" "$KERNEL_CMDLINE.modelab-backup" 2>/dev/null || true
        # /etc/kernel/cmdline is a single line of parameters.  Collapse
        # whitespace/newlines so appended parameters never end up on a
        # second line, which the UKI tools do not read as parameters.
        local content
        content=$(tr '\n' ' ' < "$KERNEL_CMDLINE" \
            | sed -E 's/(firmware_class\.path|drm\.edid_firmware)=[^ ]*//g; s/[[:space:]]+/ /g; s/^ //; s/ $//')
        if [ -n "$param" ]; then
            content="$content $param"
        fi
        printf '%s\n' "$content" > "$KERNEL_CMDLINE"
        echo "bootloader: $KERNEL_CMDLINE updated (rebuild your UKI)"

    else
        found=0
        for d in "${BOOT_ENTRY_DIRS[@]}"; do
            [ -d "$d" ] || continue
            found=1
            for entry in "$d"/*.conf; do
                [ -e "$entry" ] || continue
                case "$entry" in *fallback*) continue ;; esac
                cp -n "$entry" "$entry.modelab-backup" 2>/dev/null || true
                sed -i -E 's/ ?(firmware_class\.path|drm\.edid_firmware)=[^ ]*//g' "$entry"
                if [ -n "$param" ]; then
                    sed -i -E "s|^(options .*)$|\\1 $param|" "$entry"
                fi
            done
        done
        if [ "$found" = 1 ]; then
            echo "bootloader: systemd-boot entries updated"
        else
            echo "WARNING: no supported bootloader configuration found." >&2
            if [ -n "$param" ]; then
                echo "Add this to your kernel command line yourself: $param" >&2
            fi
        fi
    fi
}
"""


def _initramfs_snippet(layout: Layout) -> str:
    hook = _initramfs_hook_text(layout)
    return f"""
update_initramfs_config() {{
    if [ -f "$MKINITCPIO_CONF" ]; then
        local files="" f
        for f in "$FWDIR/$PREFIX"*.bin; do
            [ -e "$f" ] || continue
            files="$files $f"
        done
        if [ -n "$files" ]; then
            mkdir -p "$(dirname "$MKINITCPIO_DROPIN")"
            printf '# Managed by ModeLab\\nFILES+=(%s)\\n' "$files" \\
                > "$MKINITCPIO_DROPIN"
        else
            rm -f "$MKINITCPIO_DROPIN"
        fi
        mkinitcpio -P
        echo "initramfs: mkinitcpio rebuilt"

    elif [ -d "$(dirname "$DRACUT_DROPIN")" ] && command -v dracut >/dev/null 2>&1; then
        local items="" f
        for f in "$FWDIR/$PREFIX"*.bin; do
            [ -e "$f" ] || continue
            items="$items $f"
        done
        mkdir -p "$(dirname "$DRACUT_DROPIN")"
        if [ -n "$items" ]; then
            printf '# Managed by ModeLab\\ninstall_items+="%s "\\n' "$items" \\
                > "$DRACUT_DROPIN"
        else
            rm -f "$DRACUT_DROPIN"
        fi
        dracut --force --regenerate-all
        echo "initramfs: dracut rebuilt"

    elif command -v update-initramfs >/dev/null 2>&1; then
        if ls "$FWDIR/$PREFIX"*.bin >/dev/null 2>&1; then
            mkdir -p "$(dirname "$INITRAMFS_HOOK")"
            cat > "$INITRAMFS_HOOK" <<'HOOKEOF'
{hook}HOOKEOF
            chmod 755 "$INITRAMFS_HOOK"
        else
            rm -f "$INITRAMFS_HOOK"
        fi
        update-initramfs -u -k all
        echo "initramfs: update-initramfs rebuilt"

    else
        echo "initramfs: no supported tool found, skipped" >&2
    fi
}}
"""


def build_install_script(connector: str, edid_path: str,
                         method: str = METHOD_SYSTEMD,
                         apply_now: bool = True,
                         layout: Layout = LAYOUT) -> str:
    """Root script: install the EDID and make the kernel load it at boot."""
    if method not in (METHOD_SYSTEMD, METHOD_CMDLINE):
        raise ValueError(f"unknown persistence method: {method!r}")

    if method == METHOD_CMDLINE:
        steps = "update_bootloader\nupdate_initramfs_config"
        closing = ('echo "Done. After a reboot the mode is in the display\'s '
                   'list; select it in your display settings."')
    else:
        steps = "update_systemd" + ("\napply_now" if apply_now else "")
        closing = ('echo "Done. The mode is in the display\'s list now and is '
                   're-added at every boot. Your resolution is not changed -- '
                   'select it in your display settings."')

    dest = layout.firmware_path(connector)
    return f"""#!/bin/bash
# modelab: install a persistent EDID override for {connector} ({method})
set -eo pipefail
{_preamble(layout)}
{_systemd_snippet(layout)}
{_bootloader_snippet()}
{_initramfs_snippet(layout)}

if [ ! -s {_q(edid_path)} ]; then
    echo "ERROR: EDID file {edid_path} is missing or empty" >&2
    exit 1
fi

install -d -m 755 "$FWDIR"
install -m 644 {_q(edid_path)} {_q(dest)}
echo "installed {dest}"

{steps}

echo
{closing}
echo "To undo it, use Remove in ModeLab."
"""


def build_uninstall_script(connector: str | None = None,
                           layout: Layout = LAYOUT) -> str:
    """Root script: remove one connector's override, or all of them."""
    if connector:
        removal = (f"rm -f {_q(layout.firmware_path(connector))}\n"
                   f"echo \"removed {layout.firmware_path(connector)}\"")
    else:
        removal = ('rm -f "$FWDIR/$PREFIX"*.bin\n'
                   'echo "removed all ModeLab EDID files"')

    return f"""#!/bin/bash
# modelab: remove persistent EDID override(s)
set -eo pipefail
{_preamble(layout)}
{_systemd_snippet(layout)}
{_bootloader_snippet()}
{_initramfs_snippet(layout)}

{removal}

update_systemd

# Only touch the boot path if ModeLab put something there.
if grep -qsF "$MARKER" "$LIMINE_DEFAULT" "$GRUB_DEFAULT" 2>/dev/null \\
   || grep -qs "edid/$PREFIX" "$KERNEL_CMDLINE" 2>/dev/null \\
   || ls "${{BOOT_ENTRY_DIRS[@]}}"/*.modelab-backup >/dev/null 2>&1; then
    update_bootloader
fi
if [ -f "$MKINITCPIO_DROPIN" ] || [ -f "$DRACUT_DROPIN" ] \\
   || [ -f "$INITRAMFS_HOOK" ]; then
    update_initramfs_config
fi

# If another override is still installed (systemd method), re-apply the
# remaining list so it keeps working on the running system.  Otherwise
# drop the runtime parameter and re-probe with the stock EDID.
if ls "$FWDIR/$PREFIX"*.bin >/dev/null 2>&1; then
    if [ -x "$HELPER" ]; then
        "$HELPER" >/dev/null 2>&1 || true
    fi
else
    clear_now
fi
echo
echo "Done."
"""
