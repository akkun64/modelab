"""Command line interface for ModeLab.

Running ``modelab`` with no arguments opens the GUI.  The command line
offers the same timing calculations in scriptable form plus display
inspection, previews, applying and removal.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile

from . import APP_NAME, __version__, active, backends, envdetect, persist, preview, timings
from . import edid as edid_mod
from . import privileged
from .edid import describe_placement as edid_placement

GUI_NOTE = "Run 'modelab' without arguments (or 'modelab gui') to open the graphical interface."


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _print_json(data) -> None:
    print(json.dumps(data, indent=2))


def _parse_refresh(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not (value > 0):
        raise argparse.ArgumentTypeError("refresh rate must be positive")
    return value


def _parse_int(text: str) -> int:
    try:
        return int(text, 0)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None


def _time_parts(args) -> tuple[int, int, float]:
    return args.width, args.height, args.refresh


def _current_output(env) -> str | None:
    connected = env.connected_connectors()
    if connected:
        return connected[0].name
    outputs = envdetect.list_outputs(env)
    return outputs[0] if outputs else None


def _ask_yes_no(question: str) -> bool:
    try:
        answer = input(question + " [y/N] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer in ("y", "yes")


def _run_root_script(script: str, suffix: str =
                     ".sh", interpreter: str = "/bin/bash") -> privileged.Result:
    workdir = tempfile.mkdtemp(prefix="modelab-")
    try:
        os.chmod(workdir, 0o755)
        path = os.path.join(workdir, "script" + suffix)
        with open(path, "w") as f:
            f.write(script)
        os.chmod(path, 0o755)
        return privileged.run_as_root(
            [interpreter, path], ask_password=privileged.ask_password_terminal)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _report_root_result(result: privileged.Result, what: str) -> int:
    if result.cancelled:
        print("Cancelled.", file=sys.stderr)
        return 1
    if not result.ok:
        print(f"ERROR: {what} failed: {result.message}", file=sys.stderr)
        return 1
    if result.message:
        print(result.message)
    return 0


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_gui(_args) -> int:
    try:
        from . import gui
    except ImportError as exc:                       # pragma: no cover
        print(f"Cannot load the graphical interface: {exc}", file=sys.stderr)
        print("Python's Tk bindings (python3-tk) may not be installed.",
              file=sys.stderr)
        return 1
    return gui.main()


def cmd_calc(args) -> int:
    try:
        ml = timings.calc(args.width, args.height, args.refresh, args.standard)
    except (ValueError, timings.TimingError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    name = timings.mode_name(args.width, args.height, args.refresh)
    if args.json:
        data = ml.to_dict()
        data.update(standard=args.standard, mode_name=name,
                    xorg_modeline=ml.xorg_modeline(name),
                    description=timings.describe_timing(ml))
        _print_json(data)
        return 0
    if args.modeline_only:
        print(ml.timing_string())
        return 0
    print(f"{ml.hdisplay}x{ml.vdisplay} @ {ml.refresh:.3f} Hz actual "
          f"({timings.standard_label(args.standard)})")
    print(f"  pixel clock : {ml.clock_mhz:.3f} MHz")
    print(f"  horizontal  : {ml.hdisplay} {ml.hsync_start} "
          f"{ml.hsync_end} {ml.htotal}  (blank {ml.hblank}, sync "
          f"{ml.hsync_width})")
    print(f"  vertical    : {ml.vdisplay} {ml.vsync_start} "
          f"{ml.vsync_end} {ml.vtotal}  (blank {ml.vblank}, sync "
          f"{ml.vsync_width})")
    print(f"  rates       : {ml.hsync_khz:.3f} kHz hsync, "
          f"{ml.refresh:.3f} Hz vertical")
    print(f"  flags       : {ml.flags}")
    print(f"  modeline    : {ml.timing_string()}")
    print(f"  xorg        : {ml.xorg_modeline(name)}")
    return 0


def cmd_parse(args) -> int:
    try:
        ml = timings.parse_modeline(args.modeline)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    name = timings.mode_name(ml.hdisplay, ml.vdisplay, round(ml.refresh, 3))
    match = timings.matching_standard(ml)
    if args.json:
        data = ml.to_dict()
        data.update(mode_name=name, xorg_modeline=ml.xorg_modeline(name),
                    matches=(None if match is None else
                             {"standard": match[0], "refresh": match[1]}))
        _print_json(data)
        return 0
    print(timings.describe_timing(ml))
    print(f"  modeline : {ml.timing_string()}")
    print(f"  xorg     : {ml.xorg_modeline(name)}")
    if match:
        print(f"  matches  : {timings.standard_label(match[0])} at "
              f"{match[1]:g} Hz")
    else:
        print("  matches  : no standard formula (custom or EDID-native timings)")
    return 0


def _collect_info() -> dict:
    env = envdetect.detect()
    displays = []
    for output in envdetect.list_outputs(env):
        conn = envdetect.find_connector(env, output)
        entry = {
            "output": output,
            "connector": (f"{conn.card}-{conn.name}" if conn else None),
            "status": (conn.status if conn else "unknown"),
            "current_mode": envdetect.current_mode(env, output),
            "monitor": None,
            "edid_modes": [],
            "error": None,
        }
        if conn is not None and conn.has_edid:
            try:
                edid = edid_mod.Edid.from_connector(conn.sysfs_name)
                entry["monitor"] = edid.monitor_info().__dict__
                entry["edid_modes"] = [
                    {"width": m.width, "height": m.height,
                     "refresh": round(m.refresh, 3),
                     "pixel_clock_khz": m.pixel_clock_khz,
                     "location": m.location}
                    for m in edid.modes()]
            except edid_mod.EdidError as exc:
                entry["error"] = str(exc)
        displays.append(entry)
    return {
        "version": __version__,
        "session_type": env.session_type,
        "desktop": env.desktop,
        "compositor": env.compositor,
        "compositor_version": list(env.compositor_version),
        "gpus": [{"card": g.card, "driver": g.driver} for g in env.gpus],
        "kernel": env.kernel_release,
        "lockdown": env.lockdown,
        "initramfs_tool": env.initramfs_tool,
        "bootloader": env.bootloader,
        "nvidia_version": list(env.nvidia_version),
        "installed_overrides": persist.installed_connectors(),
        "active_cmdline": persist.active_on_cmdline(),
        "displays": displays,
    }


def cmd_info(args) -> int:
    data = _collect_info()
    if args.json:
        _print_json(data)
        return 0
    env = envdetect.detect()
    print(envdetect.environment_summary(env))
    print()
    print(envdetect.describe_capabilities(env))
    print()
    print(f"Boot: {data['bootloader']}, initramfs: "
          f"{data['initramfs_tool'] or 'unknown'}, lockdown: "
          f"{data['lockdown']}")
    installed = data["installed_overrides"]
    print("Installed persistent overrides: "
          + (", ".join(installed) if installed else "none"))
    print()
    for entry in data["displays"]:
        print(f"[{entry['output']}] {entry['status']}"
              + (f"  connector {entry['connector']}" if entry["connector"] else ""))
        mode = entry["current_mode"]
        if mode:
            print(f"  current mode : {mode[0]}x{mode[1]} @ {mode[2]:.3f} Hz")
        monitor = entry["monitor"]
        if monitor:
            info = edid_mod.MonitorInfo(**monitor)
            print(f"  monitor      : {info.summary()}")
        elif entry["error"]:
            print(f"  monitor      : {entry['error']}")
        else:
            print("  monitor      : no EDID")
        if entry["edid_modes"]:
            shown = ", ".join(
                f"{m['width']}x{m['height']}@{m['refresh']:.0f}"
                for m in entry["edid_modes"][:12])
            print(f"  EDID timings : {shown}")
        print()
    return 0


def cmd_active(_args) -> int:
    print(active.report())
    return 0


def cmd_preview(args) -> int:
    env = envdetect.detect()
    output = args.output or _current_output(env)
    if not output:
        print("ERROR: no display output found; pass --output", file=sys.stderr)
        return 1
    try:
        standard = args.standard
        if standard == "manual":
            ml = timings.parse_modeline(args.modeline)
            name = timings.mode_name(ml.hdisplay, ml.vdisplay,
                                     round(ml.refresh, 3))
            width, height, refresh = ml.hdisplay, ml.vdisplay, round(ml.refresh, 3)
        else:
            width, height, refresh = args.width, args.height, args.refresh
            ml = timings.calc(width, height, refresh, standard)
            name = timings.mode_name(width, height, refresh)
    except (ValueError, timings.TimingError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    info = None
    conn = envdetect.find_connector(env, output)
    if conn is not None and conn.has_edid:
        try:
            info = edid_mod.Edid.from_connector(conn.sysfs_name).monitor_info()
        except edid_mod.EdidError:
            info = None

    use_edid = args.edid if args.edid else None
    if env.session_type == "wayland" and args.no_edid:
        use_edid = False
    nvidia = True if args.nvidia else None
    try:
        text = preview.build_preview(
            env, output, name, ml, standard=standard, width=width,
            height=height, refresh=refresh, edid_info=info,
            use_edid=use_edid, boot_method=args.boot_method,
            nvidia=nvidia, custom_edid_path=args.custom_edid)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    print(text)
    return 0


def cmd_apply(args) -> int:
    env = envdetect.detect()
    output = args.output or _current_output(env)
    if not output:
        print("ERROR: no display output found; pass --output", file=sys.stderr)
        return 1
    try:
        if args.standard == "manual":
            ml = timings.parse_modeline(args.modeline)
            name = timings.mode_name(ml.hdisplay, ml.vdisplay,
                                     round(ml.refresh, 3))
            width, height, refresh = ml.hdisplay, ml.vdisplay, round(ml.refresh, 3)
        else:
            width, height, refresh = args.width, args.height, args.refresh
            ml = timings.calc(width, height, refresh, args.standard)
            name = timings.mode_name(width, height, refresh)
    except (ValueError, timings.TimingError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    if env.session_type == "x11":
        return _apply_x11(env, output, name, ml, args)
    if env.session_type == "wayland":
        native = None if args.edid else env.native_method(args.standard)
        if native is not None:
            return _apply_native(env, output, native, name, ml, width,
                                 height, refresh)
        return _apply_edid(env, output, ml, args)
    print("ERROR: could not detect the session type", file=sys.stderr)
    return 1


def _apply_x11(env, output: str, name: str, ml, args) -> int:
    nvidia = env.has_nvidia
    custom_edid = None
    custom_edid_path = None
    if nvidia and args.custom_edid:
        conn = envdetect.find_connector(env, output)
        if conn is None or not conn.has_edid:
            print("ERROR: no EDID available for this output", file=sys.stderr)
            return 1
        try:
            edid = edid_mod.Edid.from_connector(conn.sysfs_name)
            edid.add_mode(ml)
            custom_edid = edid.to_bytes()
        except edid_mod.EdidError as exc:
            print(f"ERROR: could not build the patched EDID: {exc}",
                  file=sys.stderr)
            return 1
        custom_edid_path = preview.CUSTOM_EDID_PATH.format(output=output)

    config = preview.build_xorg_config(
        output, name, ml, nvidia=nvidia, relax_validation=not args.no_relax,
        custom_edid_path=custom_edid_path)

    if not args.yes:
        print(config)
        print(f"This writes {preview.XORG_CONF_PATH}"
              + (f" and {custom_edid_path}" if custom_edid_path else "")
              + ". The new mode is available after restarting X.")
        if not _ask_yes_no("Continue?"):
            print("Cancelled.")
            return 1

    workdir = tempfile.mkdtemp(prefix="modelab-")
    try:
        conf_path = os.path.join(workdir, "xorg.conf")
        with open(conf_path, "w") as f:
            f.write(config)
        script = preview.build_x11_apply_script(
            config, custom_edid=custom_edid,
            custom_edid_path=custom_edid_path,
            staged_conf=conf_path,
            staged_edid=os.path.join(workdir, "customedid.bin"))
        if custom_edid is not None:
            bin_path = os.path.join(workdir, "customedid.bin")
            with open(bin_path, "wb") as f:
                f.write(custom_edid)
            os.chmod(bin_path, 0o644)
        os.chmod(workdir, 0o755)
        os.chmod(conf_path, 0o644)
        script_path = os.path.join(workdir, "apply.sh")
        with open(script_path, "w") as f:
            f.write(script)
        os.chmod(script_path, 0o755)
        result = privileged.run_as_root(
            ["/bin/bash", script_path],
            ask_password=privileged.ask_password_terminal)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    rc = _report_root_result(result, "installation")
    if rc == 0:
        print("The new mode will be available after you restart X (log out "
              "and back in). Undo by deleting "
              f"{preview.XORG_CONF_PATH}"
              + (f" and {custom_edid_path}." if custom_edid_path else "."))
    return rc


def _apply_native(env, output: str, native: str, name: str, ml,
                  width: int, height: int, refresh: float) -> int:
    if native == "kwin":
        # KWin computes the timings itself; it only knows full blanking
        # (CVT) and reduced blanking (CVT-RB).
        match = timings.matching_standard(ml)
        standard = match[0] if match else "cvt-rb"
        reduced = standard != "cvt"
        new_id, err = backends.kwin_add_custom_mode(
            output, width, height, refresh, reduced=reduced)
        if not new_id:
            print(f"ERROR: could not add the mode: {err}", file=sys.stderr)
            return 1
        ok, msg = backends.kwin_set_mode(output, new_id)
        if not ok:
            print(f"ERROR: mode added but switching failed: {msg}",
                  file=sys.stderr)
            print(f"The custom mode is still present. Remove it with: "
                  f"kscreen-doctor output.{output}.removeCustomMode.{new_id}",
                  file=sys.stderr)
            return 1
        print(f"Switched {output} to {width}x{height} at {refresh:g} Hz "
              f"(KWin mode {new_id}). KDE saves display settings "
              "automatically.")
        return 0

    if native == "sway":
        ok, msg = backends.sway_apply_modeline(output, ml.timing_string())
    elif native == "hyprland":
        ok, msg = backends.hyprland_apply_modeline(output, ml.timing_string())
    else:
        res = backends.run([
            "wlr-randr", "--output", output, "--custom-mode",
            f"{width}x{height}@{refresh:g}Hz"])
        ok, msg = res.returncode == 0, (res.stderr or res.stdout).strip()
    if not ok:
        print(f"ERROR: the compositor rejected the mode: {msg}",
              file=sys.stderr)
        return 1
    print(f"Applied {ml.hdisplay}x{ml.vdisplay} at {ml.refresh:.3f} Hz on "
          f"{output}. To keep it across logins, add the line from "
          "'modelab preview' to your compositor config.")
    return 0


def _apply_edid(env, output: str, ml, args) -> int:
    conn = envdetect.find_connector(env, output)
    if conn is None:
        print(f"ERROR: no DRM connector found for {output}", file=sys.stderr)
        return 1
    try:
        edid = edid_mod.Edid.from_connector(conn.sysfs_name)
        placement = edid.add_mode(ml)
        patched = edid.to_bytes()
    except edid_mod.EdidError as exc:
        print(f"ERROR: could not build the patched EDID: {exc}",
              file=sys.stderr)
        return 1

    method = args.boot_method
    steps = "\n".join(f"  {i}. {step}" for i, step in
                      enumerate(persist.describe_install_plan(conn.name, method), 1))
    if not args.yes:
        print(f"Add {ml.hdisplay}x{ml.vdisplay} @ {ml.refresh:.3f} Hz to "
              f"{conn.name}'s EDID as a {edid_placement(placement)} "
              f"and keep it across reboots:\n\n{steps}\n")
        if method == persist.METHOD_CMDLINE:
            print("This changes your boot configuration. If the display fails "
                  "to come up, remove the drm.edid_firmware parameter from the "
                  "kernel command line in your bootloader menu.\n")
        if not _ask_yes_no("Continue?"):
            print("Cancelled.")
            return 1

    workdir = tempfile.mkdtemp(prefix="modelab-")
    try:
        os.chmod(workdir, 0o755)
        edid_path = os.path.join(workdir, "edid.bin")
        with open(edid_path, "wb") as f:
            f.write(patched)
        os.chmod(edid_path, 0o644)
        script = persist.build_install_script(conn.name, edid_path, method)
        script_path = os.path.join(workdir, "install.sh")
        with open(script_path, "w") as f:
            f.write(script)
        os.chmod(script_path, 0o755)
        result = privileged.run_as_root(
            ["/bin/bash", script_path],
            ask_password=privileged.ask_password_terminal)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    rc = _report_root_result(result, "installation")
    if rc == 0:
        print(f"The mode was added to {conn.name}'s EDID as a "
              f"{edid_placement(placement)}. Select it in your "
              "display settings; use 'modelab remove' to undo.")
    return rc


def cmd_remove(args) -> int:
    installed = persist.installed_connectors()
    if not installed:
        print("No persistent ModeLab overrides are installed.")
        return 0
    target = None
    if args.output:
        env = envdetect.detect()
        conn = envdetect.find_connector(env, args.output)
        short = conn.name if conn else args.output.split("-", 1)[-1]
        if short in installed:
            target = short
        else:
            print(f"ERROR: no installed override for {short} "
                  f"(installed: {', '.join(installed)})", file=sys.stderr)
            return 1
    what = f"the override for {target}" if target else \
        f"all overrides ({', '.join(installed)})"
    if not args.yes and not _ask_yes_no(f"Remove {what}?"):
        print("Cancelled.")
        return 1
    result = _run_root_script(persist.build_uninstall_script(target))
    rc = _report_root_result(result, "removal")
    if rc == 0:
        print("The mode stays in the list until you reboot or replug the display.")
    return rc


# ---------------------------------------------------------------------------
# Argument parser
# ---------------------------------------------------------------------------

def _add_timing_args(p: argparse.ArgumentParser, manual: bool = True) -> None:
    p.add_argument("width", type=_parse_int, help="horizontal resolution in pixels")
    p.add_argument("height", type=_parse_int, help="vertical resolution in pixels")
    p.add_argument("refresh", type=_parse_refresh, help="refresh rate in Hz")
    p.add_argument("--standard", "-s", choices=list(timings.STANDARDS) + (["manual"] if manual else []),
                   default="cvt-rb2",
                   help="timing standard (default: cvt-rb2)")
    if manual:
        p.add_argument("--modeline", help="modeline for --standard manual")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="modelab",
        description="ModeLab - custom display resolutions and refresh rates "
                    "for Linux (X11 and Wayland).",
        epilog="With no arguments the graphical interface opens.")
    parser.add_argument("--version", action="store_true",
                        help="print the version and exit")
    parser.add_argument("--active-timings", action="store_true",
                        help="show the exact timings the kernel is scanning "
                             "out (needs root; same as 'modelab active')")
    parser.add_argument("--self-test", action="store_true",
                        help="build the GUI once, check it, and exit")
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    p = sub.add_parser("gui", help="open the graphical interface")
    p.set_defaults(func=cmd_gui)

    p = sub.add_parser("calc", help="calculate a custom timing")
    _add_timing_args(p, manual=False)
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--modeline-only", action="store_true",
                   help="print only the modeline timing string")
    p.set_defaults(func=cmd_calc)

    p = sub.add_parser("parse", help="parse and check a modeline")
    p.add_argument("modeline", help='e.g. \'173.00 1920 2048 2248 2576 1080 1083 1088 1120 -hsync +vsync\'')
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_parse)

    p = sub.add_parser("info", help="show session, displays and monitor info")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("active", help="show the exact active timings from "
                                      "the DRM debugfs state (needs root)")
    p.set_defaults(func=cmd_active)

    p = sub.add_parser("preview", help="show what would be run or written")
    _add_timing_args(p)
    p.add_argument("--output", "-o", help="display output (default: first connected)")
    p.add_argument("--edid", action="store_true",
                   help="force the EDID override route")
    p.add_argument("--no-edid", action="store_true",
                   help="never use the EDID override route")
    p.add_argument("--boot-method", choices=[persist.METHOD_SYSTEMD,
                                             persist.METHOD_CMDLINE],
                   default=persist.METHOD_SYSTEMD)
    p.add_argument("--nvidia", action="store_true",
                   help="include the NVIDIA X11 Device section")
    p.add_argument("--custom-edid", metavar="PATH",
                   help="CustomEDID path to show in the NVIDIA section")
    p.set_defaults(func=cmd_preview)

    p = sub.add_parser("apply", help="apply the mode now and/or make it permanent")
    _add_timing_args(p)
    p.add_argument("--output", "-o", help="display output (default: first connected)")
    p.add_argument("--edid", action="store_true",
                   help="use a persistent EDID override even if the compositor "
                        "could apply the mode natively")
    p.add_argument("--boot-method", choices=[persist.METHOD_SYSTEMD,
                                             persist.METHOD_CMDLINE],
                   default=persist.METHOD_SYSTEMD,
                   help="persistence method for the EDID override route")
    p.add_argument("--custom-edid", action="store_true",
                   help="on NVIDIA X11, also inject a patched EDID via "
                        "CustomEDID")
    p.add_argument("--no-relax", action="store_true",
                   help="on NVIDIA X11, keep mode validation checks enabled")
    p.add_argument("--yes", "-y", action="store_true",
                   help="do not ask for confirmation")
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser("remove", help="remove persistent ModeLab EDID overrides")
    p.add_argument("--output", "-o", help="only remove this display's override")
    p.add_argument("--yes", "-y", action="store_true",
                   help="do not ask for confirmation")
    p.set_defaults(func=cmd_remove)

    return parser


def _self_test() -> int:
    from . import gui
    return gui.self_test()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.version:
        print(f"{APP_NAME} {__version__}")
        return 0
    if args.active_timings:
        print(active.report())
        return 0
    if args.self_test:
        return _self_test()

    if not hasattr(args, "func"):
        return cmd_gui(args)
    return args.func(args) or 0


if __name__ == "__main__":
    sys.exit(main())
