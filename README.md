# ModeLab

ModeLab is a Linux Custom Resolution Utility: a graphical application and
command line tool for creating and applying custom display resolutions and
refresh rates on X11 and Wayland. It detects the session, compositor and GPU,
then uses the delivery route that works there — xrandr on X11, native custom
modes on KWin (Plasma 6.6+), sway and Hyprland, or a kernel EDID override
everywhere else.

## Features

- **X11 and Wayland aware.** Detects the real session even when launched from
  a wrapper with a stripped environment (XWayland is not mistaken for X11).
- **VESA timing calculations.** CVT, CVT reduced blanking (CVT-RB), CVT-RBv2
  and GTF. CVT and CVT-RB match `libxcvt` 0.1.3+ bit for bit (older 0.1.2
  builds use legacy horizontal-sync rounding); manual modelines are parsed
  and checked as well.
- **Test Mode with automatic revert.** A new mode is applied for 15 seconds
  and reverted automatically unless you click **Keep** (or press Enter).
- **Persistent configurations.** X11 `xorg.conf.d` snippets, KDE display
  settings, compositor config lines, or a boot-time EDID override.
- **EDID override engine.** Adds a custom timing to a copy of your display's
  EDID as a detailed timing descriptor, CTA DTD, or DisplayID Type I record.
  Can be applied live through DRM debugfs (no reboot, auto-reverts) or kept
  across boots with a systemd service or kernel command line parameter.
- **Monitor information.** Shows manufacturer, size, production date and the
  declared refresh range, horizontal frequency and maximum pixel clock, and
  warns when a requested mode exceeds those declared limits.
- **Exact active timings.** Reads the DRM debugfs atomic state to show the
  timing the kernel is actually scanning out and which formula it matches.
- **KWin stretch option.** Forces KWin to stretch a lower resolution across
  the whole panel, for internal and external monitors, via a user
  `environment.d` drop-in or a live in-memory patch.
- **Multi-display support.** Separate EDID overrides per connector share one
  firmware search directory and one kernel parameter value.
- **Live preview and CLI.** Every command the GUI would run, and every file it
  would write, is shown before anything is changed.

## Requirements

- Linux with Python 3.10 or newer.
- Tkinter (package `python3-tk` on Debian/Fedora/Arch) for the GUI.
- Runtime tools are used when present: `xrandr` on X11, `kscreen-doctor`
  (KWin), `swaymsg`, `hyprctl`, `wlr-randr`, `gdctl`, `systemctl`,
  `udevadm`, `dracut`/`mkinitcpio`/`update-initramfs`, and the bootloader's
  regeneration tool. Missing optional tools only affect the routes that need
  them.

## Running

From this directory, without installing:

```bash
python3 -m modelab                 # open the graphical interface
python3 -m modelab --help          # CLI overview
python3 -m modelab --version
```

To install the `modelab` command:

```bash
python3 -m pip install .
modelab                            # GUI
modelab calc 1920 1080 60          # timing calculation
```

## GUI walkthrough

1. Pick a display. ModeLab fills in its current mode and shows the monitor's
   declared limits.
2. Enter the width, height and refresh rate and choose a timing standard.
   CVT-RBv2 is the default where everything supports it; on KWin 6.6+ ModeLab
   starts with CVT-RB (and on other wlroots compositors with CVT), because
   those compositors can add those timings natively without root or an EDID
   override. GTF is intended for CRTs.
3. Read the preview. It shows the exact modeline, a warning if the mode is
   beyond the monitor's declared limits, and the commands or files for your
   environment.
4. **Test Mode** tries the mode for 15 seconds. If it works, press **Keep**
   (or Enter); otherwise it reverts on its own.
5. **Apply Configuration** makes it persistent. On X11 it writes
   `/etc/X11/xorg.conf.d/10-modelab.conf` (available after restarting X). On
   KWin, sway and Hyprland the mode is applied natively and the compositor
   remembers it (KDE saves display settings automatically; for sway/Hyprland
   add the preview line to your config). Elsewhere it installs an EDID
   override.

The tool never force-switches your display behind your back when installing a
persistent override: the mode is added to the display's list, and you choose
it in display settings.

### Wayland routes

| Environment | Native custom modes | Other timings |
| --- | --- | --- |
| KWin / Plasma 6.6+ | CVT (`full`) and CVT-RB (`reduced`) via `kscreen-doctor addCustomMode` | EDID override |
| sway | Any modeline via `swaymsg output … modeline` | — |
| Hyprland | Any modeline (legacy config or Lua `hyprctl eval`) | — |
| Other wlroots (labwc, Sway-derived, …) | CVT only via `wlr-randr --custom-mode` | EDID override |
| GNOME (Mutter) | None | EDID override (optional `gdctl` on GNOME 48+ to switch) |
| COSMIC / unknown | None | EDID override |
| NVIDIA on Wayland | None (driver rejects custom Wayland modes) | EDID override on NVIDIA ≥ 535 + kernel ≥ 6.2 with modeset enabled |

## Command line

With no arguments `modelab` opens the GUI. Subcommands:

```bash
modelab calc 2560 1440 144                      # human-readable timing
modelab calc 2560 1440 144 -s cvt-rb2 --json    # machine-readable
modelab calc 1920 1080 60 -s cvt --modeline-only
modelab parse '173.00 1920 2048 2248 2576 1080 1083 1088 1120 -hsync +vsync'
modelab info                                    # session, GPUs, displays, monitor info
modelab info --json
modelab preview 2560 1440 120 -o eDP-1 -s cvt-rb2
modelab preview 1920 1080 60 -o DP-1 -s gtf --boot-method cmdline
modelab preview 1920 1080 60 -o DP-1 -s manual \
    --modeline '133.32 1920 1928 1960 2000 1080 1097 1105 1111 +hsync -vsync'
modelab apply 2560 1440 120 -o eDP-1 -s cvt-rb --yes
modelab remove -o eDP-1 --yes
sudo modelab active                             # exact active timings (DRM debugfs)
modelab --active-timings                        # same as 'modelab active'
modelab --self-test                             # build the GUI once and check it
```

`apply` chooses the route automatically. Use `--edid` to force a persistent
EDID override, `--boot-method systemd` (default) or `--boot-method cmdline`
for how the override is loaded at boot, and on NVIDIA X11 `--custom-edid` /
`--no-relax` to control the patched-EDID injection and mode validation
relaxation. Commands that need root use `sudo -n`, then `pkexec`, then a
terminal password prompt.

`preview` supports `--no-edid` to never show the EDID route and `--nvidia` /
`--custom-edid PATH` to include the X11 NVIDIA Device section.

## EDID overrides

The EDID engine decodes and re-encodes checksums, detailed timing descriptors
and DisplayID Type I records:

1. A free 18-byte descriptor slot in the base EDID block is preferred.
2. If the base block is full, a free DTD slot in a CTA-861 extension is used.
3. If a timing cannot fit a DTD (for example pixel clock above 655.35 MHz, or
   values too large for the 12-bit fields) or no DTD slot is free, a
   DisplayID Type I record is added to an existing DisplayID extension or a
   new extension block is appended (up to four 128-byte blocks in total).
4. All other bytes and timings are left untouched, and every block checksum
   is updated. If the EDID is full, ModeLab raises an error instead of
   corrupting it.

### Test Mode override (tempered, no reboot)

The patched EDID is written to
`/sys/kernel/debug/dri/<minor>/<connector>/edid_override`, followed by a
hotplug trigger. A watchdog script reverts it after the test period unless
the Keep flag `/run/modelab-keep-<connector>` exists. Reverting writes the
literal bytes `reset` (no trailing newline). This route needs root and a
kernel that allows debugfs EDID overrides; with kernel lockdown
(`integrity`/`confidentiality`) debugfs may reject the write.

### Persistent override: systemd service (default)

- Firmware file: `/var/lib/modelab/firmware/edid/modelab-<connector>.bin`
- Firmware search path: `/var/lib/modelab/firmware`
- Boot service: `/etc/systemd/system/modelab-edid.service`
- Helper: `/var/lib/modelab/apply-edid.sh`
- Tuning: `/etc/default/modelab` (`MODELAB_SETTLE_DELAY` default 1 second,
  `MODELAB_PROBE_WAIT` default 150 tenths of a second)

The service runs early at boot, waits for udev and connector probing, points
the firmware loader at ModeLab's directory (works with a read-only `/usr`),
sets `drm.edid_firmware=<connector>:edid/modelab-<connector>.bin` and
re-probes the connector. It does not edit bootloader configuration. Installing
it also applies the override to the running system when possible.

### Persistent override: kernel command line

Adds `firmware_class.path=/var/lib/modelab/firmware` and
`drm.edid_firmware=<connector>:edid/modelab-<connector>.bin`, and copies the
EDID into the initramfs. Updates are handled for GRUB, Limine, systemd-boot
UKI (`/etc/kernel/cmdline`), and systemd-boot entry files. Initramfs
regeneration works with `mkinitcpio`, `dracut` and `initramfs-tools`.

> **Caution:** This method changes boot configuration. If a display fails to
> come up, remove the `drm.edid_firmware` parameter from the kernel command
> line in the bootloader menu. ModeLab keeps `.modelab-backup` copies of the
> files it edits and can remove its changes with `modelab remove`.

`modelab remove` removes all overrides, or one connector with
`--output`. With the systemd method, removing one of several overrides keeps
the remaining ones applied.

## KWin stretch

For stretched lower resolutions on KWin (useful for competitive shooters):

- **Login (persistent):** writes
  `~/.config/environment.d/modelab-stretch.conf` with
  `KWIN_DRM_FORCE_SCALING_MODE=FULL` (or `FULL_ASPECT`, `CENTER`,
  `INTEGER`). Takes effect after logging out and back in.
- **Live:** locates KWin's static `KWIN_DRM_FORCE_SCALING_MODE` optional in
  the running `libkwin` by byte signature and sets it immediately (root
  required; lasts until KWin exits). The live patch supports `off`, `full`,
  `center` and `full_aspect`, does nothing if the signature is not found,
  and is reverted when you turn stretch off and forget the saved setting.

## Active timings

`sudo modelab active` (or `sudo modelab --active-timings`) parses
`/sys/kernel/debug/dri/*/state` and prints each active connector's exact
modeline, refresh rate, pixel clock, horizontal frequency, interlace flag,
and whether it matches CVT, CVT-RB, CVT-RBv2 or GTF.

## Files ModeLab creates

- `/etc/X11/xorg.conf.d/10-modelab.conf` — X11 configuration
- `/etc/X11/modelab-<output>.bin` — optional NVIDIA X11 `CustomEDID`
- `/var/lib/modelab/firmware/edid/modelab-<connector>.bin`
- `/var/lib/modelab/apply-edid.sh`
- `/etc/systemd/system/modelab-edid.service`
- `/etc/default/modelab`
- `/run/modelab-keep-<connector>` — temporary Test Mode keep flag
- `/tmp/modelab-watchdog-*.sh` — self-reverting watchdog
- `~/.config/environment.d/modelab-stretch.conf` — KWin stretch setting
- Bootloader drop-ins/edits: `/etc/default/grub` (+ `.modelab-backup`),
  `/etc/default/limine` (+ backup), `/etc/kernel/cmdline` (+ backup),
  `boot/loader/entries/*.conf` (+ backup), `/etc/dracut.conf.d/99-modelab.conf`,
  `/etc/mkinitcpio.conf.d/99-modelab.conf`,
  `/etc/initramfs-tools/hooks/modelab`

## Tests

The test suite uses only `unittest` from the standard library:

```bash
python3 -m unittest discover -s tests
```

It includes:

- differential checks of CVT and CVT-RB against `libxcvt.so.0` 0.1.3+ when
  installed (older 0.1.2 builds are skipped; set `MODELAB_LIBXCVT` to test
  against a specific library), plus known reference modelines for CVT,
  CVT-RB, CVT-RBv2 and GTF;
- EDID round-trips, checksums, DTD/DisplayID encoding, placement and
  overflow limits;
- session/compositor detection (including XWayland and NVIDIA routing) and
  xrandr/kscreen/sway/Hyprland/wlroots parsers;
- generated shell and Python scripts executed against fake filesystems, with
  stubbed system tools, covering install, uninstall, multi-display handling,
  watchdog revert and keep flags;
- preview generation, CLI commands and GUI construction (`--self-test` and
  interactive preview tests are skipped automatically without a display).

## Safety

Incorrect timings can produce a black screen. Test Mode reverts by itself,
and EDID Test Mode has a dead-man watchdog, but for permanent changes always
keep a way back in (another TTY, SSH, or removing the configuration from a
working display/bootloader entry). The `cmdline` method edits boot files; the
default `systemd` method does not.
