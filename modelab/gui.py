"""Tkinter graphical interface for ModeLab."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

from . import APP_NAME, __version__, backends, envdetect, persist, preview, stretch, timings
from . import edid as edid_mod
from . import override, privileged
from .edid import EdidError
from .timings import TimingError

TEST_REVERT_SECONDS = 15


def default_standard(env) -> str:
    """Best default timing standard for this session.

    CVT-RBv2 is the usual recommendation, but KWin only generates CVT and
    CVT-RB itself and wlroots only CVT.  Starting with a standard the
    compositor can apply natively means Test Mode works without root or
    an EDID override; the other standards remain one click away.
    """
    if env.session_type == "wayland" and env.native_method("cvt-rb2") is None:
        for candidate in ("cvt-rb", "cvt"):
            if env.native_method(candidate):
                return candidate
    return "cvt-rb2"


# ---------------------------------------------------------------------------
# Small Tk helpers
# ---------------------------------------------------------------------------

def _center_over_parent(dialog, parent) -> None:
    dialog.update_idletasks()
    width = dialog.winfo_reqwidth()
    height = dialog.winfo_reqheight()
    x = parent.winfo_rootx() + (parent.winfo_width() - width) // 2
    y = parent.winfo_rooty() + (parent.winfo_height() - height) // 3
    dialog.geometry(f"{width}x{height}+{max(x, 0)}+{max(y, 0)}")


class ScrollableFrame:
    """A vertically scrollable container; add children to ``.inner``."""

    def __init__(self, parent, tk, ttk):
        self.tk = tk
        self.frame = ttk.Frame(parent)
        self.canvas = tk.Canvas(self.frame, highlightthickness=0,
                                borderwidth=0)
        self.vbar = ttk.Scrollbar(self.frame, orient="vertical",
                                  command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.vbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.inner = ttk.Frame(self.canvas, padding=10)
        self._window = self.canvas.create_window((0, 0), window=self.inner,
                                                 anchor="nw")
        self.inner.bind("<Configure>", self._on_inner_configure)
        self.canvas.bind("<Configure>", self._on_canvas_configure)
        self.canvas.bind("<Enter>", self._bind_wheel)
        self.canvas.bind("<Leave>", self._unbind_wheel)

    def pack(self, **kwargs):
        self.frame.pack(**kwargs)
        return self

    def _on_inner_configure(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas_configure(self, event):
        self.canvas.itemconfigure(self._window, width=event.width)

    def _bind_wheel(self, _event=None):
        self.canvas.bind_all("<MouseWheel>", self._on_wheel)
        self.canvas.bind_all("<Button-4>", self._on_wheel)
        self.canvas.bind_all("<Button-5>", self._on_wheel)

    def _unbind_wheel(self, _event=None):
        self.canvas.unbind_all("<MouseWheel>")
        self.canvas.unbind_all("<Button-4>")
        self.canvas.unbind_all("<Button-5>")

    def _on_wheel(self, event):
        if getattr(event, "num", None) == 4:
            delta = -1
        elif getattr(event, "num", None) == 5:
            delta = 1
        elif event.delta:
            delta = -1 if event.delta > 0 else 1
        else:
            return
        self.canvas.yview_scroll(delta, "units")


# ---------------------------------------------------------------------------
# Password prompt
# ---------------------------------------------------------------------------

def make_password_prompt(tk, ttk, root):
    """Return a callback asking for the sudo password with a Tk dialog."""

    class PasswordPrompt:
        def __init__(self, message, retry=False):
            self.result: str | None = None
            self.dialog = tk.Toplevel(root)
            self.dialog.title("Administrator access")
            self.dialog.transient(root)
            self.dialog.resizable(False, False)
            self.dialog.grab_set()
            self.dialog.protocol("WM_DELETE_WINDOW", self.cancel)

            text = message
            if retry:
                text += "\n\nIncorrect password. Please try again."
            ttk.Label(self.dialog, text=text, justify="center",
                      wraplength=380).pack(padx=16, pady=(14, 8))

            row = ttk.Frame(self.dialog)
            row.pack(padx=16, pady=4)
            ttk.Label(row, text="Password:").pack(side="left", padx=(0, 6))
            self.password_var = tk.StringVar()
            self.entry = ttk.Entry(row, textvariable=self.password_var,
                                   show="*", width=28)
            self.entry.pack(side="left")
            self.entry.focus_set()

            buttons = ttk.Frame(self.dialog)
            buttons.pack(pady=(10, 14))
            ttk.Button(buttons, text="OK", command=self.accept).pack(
                side="left", padx=6)
            ttk.Button(buttons, text="Cancel", command=self.cancel).pack(
                side="left", padx=6)
            self.dialog.bind("<Return>", lambda _e: self.accept())
            self.dialog.bind("<Escape>", lambda _e: self.cancel())

        def accept(self):
            self.result = self.password_var.get()
            self.password_var.set("")
            self.dialog.destroy()

        def cancel(self):
            self.result = None
            self.dialog.destroy()

        def run(self):
            _center_over_parent(self.dialog, root)
            root.wait_window(self.dialog)
            return self.result

    def ask(message, retry=False):
        return PasswordPrompt(message, retry).run()

    return ask


# ---------------------------------------------------------------------------
# Application
# ---------------------------------------------------------------------------

class ModeLabApp:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = root
        self.root.title(f"{APP_NAME} - Custom Resolution Utility")
        self.root.geometry("920x1000")
        self.root.minsize(680, 560)

        self.env = envdetect.detect()
        self._edid_info = None
        self._workdir_path: str | None = None

        self._build_variables()
        self._build_ui()
        self.load_current_settings()
        self._bind_validators()
        self._on_standard_change()

    # -- state ---------------------------------------------------------------

    def _build_variables(self):
        tk = self.tk
        self.displays = self.get_displays()
        self.display_var = tk.StringVar(
            value=self.displays[0] if self.displays else "")
        self.width_var = tk.StringVar(value="1920")
        self.height_var = tk.StringVar(value="1080")
        self.refresh_var = tk.StringVar(value="75")
        self.standard_var = tk.StringVar(value=default_standard(self.env))
        self.modeline_var = tk.StringVar()
        self.boot_method_var = tk.BooleanVar(value=False)
        self.relax_validation = tk.BooleanVar(
            value=self.env.has_nvidia and self.env.session_type == "x11")
        self.nvidia_customedid = tk.BooleanVar(
            value=self.env.has_nvidia and self.env.session_type == "x11")
        self.stretch_mode_var = tk.StringVar(value="off")
        self.monitor_var = tk.StringVar()
        self.method_hint_var = tk.StringVar()
        self.status_var = tk.StringVar()
        self.stretch_status_var = tk.StringVar()

    # -- construction --------------------------------------------------------

    def _build_ui(self):
        tk, ttk = self.tk, self.ttk
        self.scroll = ScrollableFrame(self.root, tk, ttk)
        self.scroll.pack(fill="both", expand=True)
        main = self.scroll.inner
        main.grid_columnconfigure(0, weight=1)
        self.main_frame = main

        self._build_environment(main, 0)
        self._build_display(main, 1)
        self._build_resolution(main, 2)
        self._build_timing(main, 3)
        row = 4
        if self._build_stretch(main, row):
            row += 1
        self._build_preview(main, row)
        self._build_actions(main, row + 1)
        self._build_status(main, row + 2)

    def _build_environment(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(parent, text="Environment", padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        ttk.Label(frame, text=envdetect.environment_summary(self.env)
                  ).grid(row=0, column=0, sticky="w", padx=4)
        ttk.Label(frame, text=envdetect.describe_capabilities(self.env),
                  wraplength=820, foreground="#555555", justify="left"
                  ).grid(row=1, column=0, sticky="w", padx=4, pady=(3, 0))

    def _build_display(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(parent, text="Display", padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        self.display_combo = ttk.Combobox(
            frame, textvariable=self.display_var, values=self.displays,
            state="readonly")
        self.display_combo.grid(row=0, column=0, sticky="ew", padx=4, pady=2)
        self.display_combo.bind("<<ComboboxSelected>>",
                                lambda _e: self.load_current_settings())
        ttk.Button(frame, text="Read Current Mode",
                   command=lambda: self.load_current_settings(quiet=False)
                   ).grid(row=0, column=1, padx=4, pady=2)

        self.monitor_label = ttk.Label(frame, textvariable=self.monitor_var,
                                       wraplength=820, foreground="#555555",
                                       justify="left")
        self.monitor_label.grid(row=1, column=0, columnspan=2, sticky="w",
                                padx=4, pady=(3, 0))

    def _build_resolution(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(parent, text="Resolution", padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))

        entries = (("Width:", self.width_var, "px"),
                   ("Height:", self.height_var, "px"),
                   ("Refresh rate:", self.refresh_var, "Hz"))
        for col, (label, var, unit) in enumerate(entries):
            ttk.Label(frame, text=label).grid(row=0, column=col * 3,
                                              sticky="e", padx=(6, 3), pady=3)
            ttk.Entry(frame, textvariable=var, width=8).grid(
                row=0, column=col * 3 + 1, sticky="w", pady=3)
            ttk.Label(frame, text=unit).grid(row=0, column=col * 3 + 2,
                                             sticky="w", padx=(3, 10), pady=3)

    def _build_timing(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(parent, text="Timing Standard", padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        options = (
            ("CVT-RBv2 - reduced blanking v2 (recommended for modern displays)",
             "cvt-rb2"),
            ("CVT-RB - reduced blanking v1", "cvt-rb"),
            ("CVT - standard full blanking", "cvt"),
            ("GTF - Generalized Timing Formula (CRT monitors)", "gtf"),
            ("Manual - paste an exact modeline (e.g. from Windows CRU)",
             "manual"),
        )
        self._manual_row_index = len(options)
        for index, (label, value) in enumerate(options):
            ttk.Radiobutton(frame, text=label, variable=self.standard_var,
                            value=value, command=self._on_standard_change
                            ).grid(row=index, column=0, sticky="w", padx=4)

        description = ttk.Label(frame, text="", wraplength=820,
                                foreground="#555555", justify="left")
        description.grid(row=self._manual_row_index + 1, column=0, sticky="w",
                         padx=22, pady=(1, 3))
        self.standard_description = description

        self.manual_row = ttk.Frame(frame)
        ttk.Label(self.manual_row, text="Modeline:").pack(side="left",
                                                          padx=(22, 4))
        self.manual_entry = ttk.Entry(self.manual_row,
                                      textvariable=self.modeline_var, width=70)
        self.manual_entry.pack(side="left", fill="x", expand=True)

        options_row = self._manual_row_index + 2
        self.boot_method_check = ttk.Checkbutton(
            frame,
            text="EDID override: apply from the kernel command line instead of "
                 "a boot service (only needed for the boot console / login "
                 "screen; edits your boot configuration)",
            variable=self.boot_method_var, command=self.generate_preview)
        self.boot_method_check.grid(row=options_row, column=0, sticky="w",
                                    padx=4, pady=(6, 0))
        options_row += 1

        self._nvidia_x11 = self.env.has_nvidia and self.env.session_type == "x11"
        if self._nvidia_x11:
            ttk.Checkbutton(
                frame,
                text="NVIDIA: skip EDID and pixel clock checks (needed to "
                     "force out-of-spec modes)",
                variable=self.relax_validation,
                command=self.generate_preview
            ).grid(row=options_row, column=0, sticky="w", padx=4, pady=(4, 0))
            options_row += 1
            ttk.Checkbutton(
                frame,
                text="NVIDIA: inject a patched EDID (CustomEDID) - needed on "
                     "driver 580.105.08+ where forced modes are ignored",
                variable=self.nvidia_customedid,
                command=self.generate_preview
            ).grid(row=options_row, column=0, sticky="w", padx=4, pady=(2, 0))
            options_row += 1

    def _build_stretch(self, parent, row) -> bool:
        """Scaling options, built only when KWin is the compositor."""
        if self.env.compositor != "kwin":
            return False
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(
            parent, text="Stretch to fill the screen (KWin)", padding=6)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 8))
        frame.grid_columnconfigure(0, weight=1)

        options = (
            ("Don't force scaling (KWin only scales internal laptop panels)",
             "off"),
            ("Stretch to fill (distorts aspect ratio; for stretched-res gaming)",
             "full"),
            ("Fill keeping aspect ratio (may add black bars)", "full_aspect"),
        )
        for index, (label, value) in enumerate(options):
            ttk.Radiobutton(frame, text=label, variable=self.stretch_mode_var,
                            value=value).grid(row=index, column=0, sticky="w",
                                              padx=4)

        buttons = ttk.Frame(frame)
        buttons.grid(row=len(options), column=0, sticky="w", padx=4,
                     pady=(6, 0))
        ttk.Button(buttons, text="Apply stretch",
                   command=self.apply_stretch).pack(side="left")
        self.stretch_revert_btn = ttk.Button(buttons, text="Turn off + forget",
                                             command=self.revert_stretch)
        ttk.Label(frame, textvariable=self.stretch_status_var,
                  wraplength=820, foreground="#555555", justify="left"
                  ).grid(row=len(options) + 1, column=0, sticky="w", padx=4,
                         pady=(4, 0))
        self.refresh_stretch_status()
        return True

    def _build_preview(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.LabelFrame(parent, text="Configuration Preview", padding=6)
        frame.grid(row=row, column=0, sticky="nsew", pady=(0, 8))
        parent.grid_rowconfigure(row, weight=1)
        frame.grid_columnconfigure(0, weight=1)
        frame.grid_rowconfigure(0, weight=1)

        self.preview_text = tk.Text(frame, height=14, width=84, wrap="none",
                                    font="TkFixedFont")
        self.preview_text.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        ybar = ttk.Scrollbar(frame, orient="vertical",
                             command=self.preview_text.yview)
        ybar.grid(row=0, column=1, sticky="ns")
        xbar = ttk.Scrollbar(frame, orient="horizontal",
                             command=self.preview_text.xview)
        xbar.grid(row=1, column=0, sticky="ew")
        self.preview_text.configure(yscrollcommand=ybar.set,
                                    xscrollcommand=xbar.set)

    def _build_actions(self, parent, row):
        tk, ttk = self.tk, self.ttk
        frame = ttk.Frame(parent)
        frame.grid(row=row, column=0, sticky="ew", pady=(0, 4))
        frame.grid_columnconfigure(1, weight=1)

        ttk.Button(frame, text="Regenerate Preview",
                   command=self.generate_preview).grid(row=0, column=0, padx=4)

        self.test_btn = ttk.Button(
            frame,
            text=f"Test Mode ({TEST_REVERT_SECONDS}s auto-revert)",
            command=self.test_mode)
        self.test_btn.grid(row=0, column=2, padx=4)

        self.apply_btn = ttk.Button(frame, text="Apply Configuration",
                                    command=self.apply_configuration)
        self.apply_btn.grid(row=0, column=3, padx=4)

        self.remove_btn = ttk.Button(frame, text="Remove",
                                     command=self.remove_persistent_override)
        self.remove_btn.grid(row=0, column=4, padx=4)
        self.refresh_remove_button()

        ttk.Label(frame, textvariable=self.method_hint_var,
                  foreground="#555555").grid(row=1, column=0, columnspan=5,
                                             sticky="w", padx=4, pady=(6, 0))

    def _build_status(self, parent, row):
        ttk = self.ttk
        ttk.Label(parent, textvariable=self.status_var, wraplength=840
                  ).grid(row=row, column=0, sticky="ew", pady=(0, 8))

    def _bind_validators(self):
        for var in (self.width_var, self.height_var, self.refresh_var):
            var.trace_add("write", lambda *_a: self.generate_preview())
        self.modeline_var.trace_add("write", lambda *_a: self.generate_preview())

    # -- discovery -----------------------------------------------------------

    def get_displays(self) -> list[str]:
        names = envdetect.list_outputs(self.env)
        return names if names else ["DP-1"]

    def _drm_connector_for(self, output: str) -> str:
        return preview.drm_connector_name(self.env, output)

    def _edid_for_output(self, output: str):
        """Read the source EDID for `output` (or the sole connected display)."""
        try:
            return edid_mod.Edid.from_connector(self._drm_connector_for(output))
        except EdidError:
            pass
        connected = [c for c in self.env.connectors
                     if c.status == "connected" and c.has_edid]
        if len(connected) == 1:
            return edid_mod.Edid.from_connector(connected[0].sysfs_name)
        raise EdidError(
            "could not read this display's EDID to patch it "
            f"(connected displays with an EDID: {len(connected)})")

    def describe_monitor(self):
        output = self.display_var.get()
        try:
            info = edid_mod.Edid.from_connector(
                self._drm_connector_for(output)).monitor_info()
        except EdidError:
            self._edid_info = None
            self.monitor_var.set("No EDID available for this output.")
            return
        self._edid_info = info
        self.monitor_var.set(info.summary())

    def load_current_settings(self, quiet: bool = True):
        """Fill the inputs from the selected display's active mode."""
        self.describe_monitor()
        output = self.display_var.get()
        mode = envdetect.current_mode(self.env, output)
        if mode:
            width, height, refresh = mode
            self.width_var.set(str(width))
            self.height_var.set(str(height))
            self.refresh_var.set(f"{round(refresh, 3):g}")
            self.status_var.set(
                f"Loaded current mode of {output}: {width}x{height} at "
                f"{round(refresh, 3):g} Hz")
        else:
            self.generate_preview()
            if not quiet:
                from tkinter import messagebox
                messagebox.showerror(
                    "Error", f"Could not read the current mode of {output}.")

    # -- timing selection ----------------------------------------------------

    def read_inputs(self) -> tuple[int, int, float]:
        try:
            width = int(self.width_var.get().strip())
            height = int(self.height_var.get().strip())
            refresh = float(self.refresh_var.get().strip())
        except ValueError:
            raise ValueError(
                "width, height and refresh rate must be numbers") from None
        if width <= 0 or height <= 0 or refresh <= 0:
            raise ValueError("width, height and refresh rate must be positive")
        return width, height, refresh

    def current_modeline(self):
        standard = self.standard_var.get()
        if standard == "manual":
            ml = timings.parse_modeline(self.modeline_var.get())
            name = f"{ml.hdisplay}x{ml.vdisplay}_{ml.actual_refresh:g}"
            return name, ml
        width, height, refresh = self.read_inputs()
        try:
            ml = timings.calc(width, height, refresh, standard)
        except TimingError as exc:
            raise ValueError(str(exc)) from None
        return timings.mode_name(width, height, refresh), ml

    def _on_standard_change(self):
        standard = self.standard_var.get()
        if standard == "manual":
            self.manual_row.grid(row=self._manual_row_index, column=0,
                                 sticky="ew", pady=(2, 4), padx=4)
            if not self.modeline_var.get().strip():
                try:
                    width, height, refresh = self.read_inputs()
                    self.modeline_var.set(
                        timings.calc(width, height, refresh, "cvt-rb2")
                        .timing_string())
                except (ValueError, TimingError):
                    pass
        else:
            self.manual_row.grid_remove()
        self.generate_preview()

    def use_edid_method(self) -> bool:
        """True when the timings can only be delivered through the EDID."""
        if self.env.session_type == "x11":
            return False
        return self.env.native_method(self.standard_var.get()) is None

    def _standard_text(self) -> str:
        standard = self.standard_var.get()
        if standard == "manual":
            return ("Paste the timing part of a modeline: clock in MHz, eight "
                    "timing values, then optional +hsync/+vsync flags. "
                    "Example: 133.32 1920 1928 1960 2000 1080 1097 1105 1111 "
                    "+hsync -vsync")
        return timings.STANDARD_DESCRIPTIONS.get(standard, "")

    # -- preview -------------------------------------------------------------

    def generate_preview(self):
        standard = self.standard_var.get()
        self.standard_description.config(text=self._standard_text())

        try:
            name, ml = self.current_modeline()
        except ValueError as exc:
            if standard == "manual":
                self.preview_text.delete("1.0", "end")
                self.preview_text.insert(
                    "1.0",
                    "# Enter a modeline like:\n"
                    "#   133.32 1920 1928 1960 2000 1080 1097 1105 1111 "
                    "+hsync -vsync\n"
                    "# (clock in MHz, then the eight timing values, then "
                    "optional sync flags)\n#\n"
                    f"# {exc}\n")
                self.method_hint_var.set("Method: enter a valid modeline.")
            else:
                self.preview_text.delete("1.0", "end")
                self.preview_text.insert("1.0", f"# {exc}\n")
                self.method_hint_var.set(f"Method: invalid input: {exc}")
            return

        output = self.display_var.get()
        use_edid = self.use_edid_method()
        try:
            width, height, refresh = self.read_inputs()
        except ValueError:
            width, height = ml.hdisplay, ml.vdisplay
            refresh = round(ml.refresh, 3)
        if standard == "manual":
            width, height, refresh = ml.hdisplay, ml.vdisplay, round(ml.refresh, 3)

        boot_method = (persist.METHOD_CMDLINE if self.boot_method_var.get()
                       else persist.METHOD_SYSTEMD)
        custom_edid_path = None
        if self.env.session_type == "x11" and self._nvidia_x11 \
                and self.nvidia_customedid.get():
            custom_edid_path = preview.CUSTOM_EDID_PATH.format(output=output)

        try:
            text = preview.build_preview(
                self.env, output, name, ml, standard=standard,
                width=width, height=height, refresh=refresh,
                edid_info=self._edid_info, use_edid=use_edid,
                boot_method=boot_method,
                nvidia=self._nvidia_x11,
                relax_validation=bool(self.relax_validation.get()),
                custom_edid_path=custom_edid_path)
        except (ValueError, EdidError) as exc:
            text = f"# {exc}\n"

        self.preview_text.delete("1.0", "end")
        self.preview_text.insert("1.0", text)

        if self.env.session_type == "x11":
            hint = ("Method: xrandr and xorg.conf. Use Test Mode to try it, "
                    "then Apply Configuration to save it.")
        elif use_edid:
            hint = "Method: EDID override (needs root). Use Test Mode to try it."
        else:
            hint = (f"Method: {self.env.compositor} (no root needed). "
                    "Use Test Mode to try it.")
        self.method_hint_var.set(hint)

        state = ["!disabled"] if use_edid else ["disabled"]
        self.boot_method_check.state(state)

    # -- privileged helpers --------------------------------------------------

    def _ask_password(self, message, retry=False):
        if not getattr(self, "_password_prompt", None):
            self._password_prompt = make_password_prompt(
                self.tk, self.ttk, self.root)
        return self._password_prompt(message, retry)

    def _work_dir(self) -> str:
        if not self._workdir_path:
            self._workdir_path = tempfile.mkdtemp(prefix="modelab-")
            os.chmod(self._workdir_path, 0o755)
        return self._workdir_path

    def _run_root_script(self, script: str, name: str,
                         interpreter: str = "/bin/bash") -> privileged.Result:
        path = os.path.join(self._work_dir(), name)
        with open(path, "w") as f:
            f.write(script)
        os.chmod(path, 0o755)
        return privileged.run_as_root([interpreter, path],
                                      ask_password=self._ask_password)

    @staticmethod
    def _python_interpreter() -> str:
        for candidate in ("/usr/bin/python3", shutil.which("python3")):
            if candidate and os.path.exists(candidate):
                return candidate
        return sys.executable

    def _error(self, title: str, message: str) -> None:
        from tkinter import messagebox
        messagebox.showerror(title, message)

    def _info(self, title: str, message: str) -> None:
        from tkinter import messagebox
        messagebox.showinfo(title, message)

    def _confirm(self, title: str, message: str) -> bool:
        from tkinter import messagebox
        return bool(messagebox.askyesno(title, message))

    # -- EDID backend --------------------------------------------------------

    def _build_patched_edid(self, output: str, ml):
        """(patched_bytes, placement, connector) for the display."""
        conn = envdetect.find_connector(self.env, output)
        if conn is None or not conn.has_edid:
            raise EdidError(f"no EDID is available for {output}")
        edid = self._edid_for_output(output)
        placement = edid.add_mode(ml)
        return edid.to_bytes(), placement, conn

    def _test_mode_edid(self, output: str, ml):
        try:
            patched, placement, conn = self._build_patched_edid(output, ml)
        except EdidError as exc:
            self._error("Error", f"Could not build the EDID:\n{exc}")
            return

        try:
            width, height, refresh = self.read_inputs()
            if self.standard_var.get() == "manual":
                width, height = ml.hdisplay, ml.vdisplay
                refresh = round(ml.refresh, 3)
        except ValueError:
            width, height, refresh = ml.hdisplay, ml.vdisplay, round(ml.refresh, 3)

        edid_path = os.path.join(self._work_dir(), f"{conn.name}.bin")
        with open(edid_path, "wb") as f:
            f.write(patched)
        os.chmod(edid_path, 0o644)

        previous = envdetect.current_mode(self.env, output)
        script = override.build_test_script(
            conn.card, conn.name, edid_path, TEST_REVERT_SECONDS + 20)
        result = self._run_root_script(script, "test-override.sh")
        if result.cancelled:
            self.status_var.set("Cancelled.")
            return
        if not result.ok:
            self._error(
                "Error",
                f"Could not apply the EDID override:\n{result.message}\n\n"
                "This needs root access, and debugfs must not be restricted "
                "by kernel lockdown.\n\n"
                "On KWin 6.6+ and wlroots compositors, selecting CVT-RB or "
                "CVT lets the compositor add the mode natively, without an "
                "EDID override or root.")
            return

        def remove_override():
            self._run_root_script(
                override.build_revert_script(conn.card, conn.name),
                "revert-override.sh")

        if not backends.wait_for_mode(conn.card, conn.name, width, height):
            remove_override()
            self._error(
                "Error",
                f"The kernel did not pick up {width}x{height} after the EDID "
                "was applied.\n\nThe driver most likely rejected it: the pixel "
                "clock may be beyond what the connection can carry. Check "
                "dmesg.")
            return

        ok, message = backends.switch_to_mode_id(
            self.env, output, width, height, refresh)
        if not ok:
            self.status_var.set(
                f"Mode added to {output}, but it could not be selected "
                "automatically.")
            keep = self._confirm(
                "Added, but not applied",
                f"{width}x{height} at {refresh:g} Hz was added to {output}, "
                f"but ModeLab could not switch to it:\n\n{message}\n\n"
                "Keep the mode available so you can select it yourself?")
            if keep:
                self._run_root_script(
                    override.build_keep_script(conn.name), "keep-override.sh")
                self.status_var.set("Mode kept for this session.")
            else:
                remove_override()
                self.status_var.set("Reverted.")
            return

        def revert():
            # Leave the custom mode before removing the EDID that defines
            # it, or the output is left on a mode that no longer exists.
            if previous:
                pw, ph, pr = previous
                backends.set_mode(self.env, output, pw, ph, pr)
                time.sleep(1.0)
            remove_override()

        def keep():
            self._run_root_script(
                override.build_keep_script(conn.name), "keep-override.sh")

        self.status_var.set(
            f"Testing {width}x{height} at {refresh:g} Hz on {output}.")
        self._show_revert_dialog(
            output, revert,
            keep_status="Mode kept for this session. Use Apply Configuration "
                        "to keep it after a reboot.",
            on_keep=keep,
            message=f"{output} is now running at {width}x{height}, "
                    f"{refresh:g} Hz\n(added to the EDID as "
                    f"{edid_mod.describe_placement(placement)}).")

    def _apply_edid_override(self, output: str, ml):
        try:
            patched, placement, conn = self._build_patched_edid(output, ml)
        except EdidError as exc:
            self._error("Error", f"Could not build the EDID:\n{exc}")
            return

        method = (persist.METHOD_CMDLINE if self.boot_method_var.get()
                  else persist.METHOD_SYSTEMD)
        steps = "\n".join(
            f"  {i}. {step}" for i, step in
            enumerate(persist.describe_install_plan(conn.name, method), 1))
        if method == persist.METHOD_CMDLINE:
            warning = ("\nThis changes your boot configuration. If the display "
                       "ever fails to come up, remove the drm.edid_firmware "
                       "parameter from the kernel command line in your "
                       "bootloader menu.\n")
        else:
            warning = ("\nYour boot configuration is not touched, so this "
                       "cannot stop the machine from booting.\n")

        if not self._confirm(
                "Make permanent",
                "This keeps the mode in the display's list at every boot. It "
                "does not change your resolution -- you still select the mode "
                f"yourself in your display settings.\n\n{steps}\n{warning}\n"
                "Continue?"):
            return

        edid_path = os.path.join(self._work_dir(),
                                 f"{conn.name}-persist.bin")
        with open(edid_path, "wb") as f:
            f.write(patched)
        os.chmod(edid_path, 0o644)

        result = self._run_root_script(
            persist.build_install_script(conn.name, edid_path, method),
            "install.sh")
        self.refresh_remove_button()
        if result.cancelled:
            self.status_var.set("Cancelled.")
            return
        if result.ok:
            if method == persist.METHOD_CMDLINE:
                when = ("After a reboot the mode is in the display's list. "
                        "Select it in your display settings.")
            else:
                when = ("The mode is in the display's list now and is re-added "
                        "at every boot. Select it in your display settings -- "
                        "your resolution is not changed automatically.")
            self._info(
                "Installed",
                f"The mode was added to {output}'s EDID as a "
                f"{edid_mod.describe_placement(placement)}.\n\n{when}\n\n"
                "Use Remove to undo it.")
            self.status_var.set(
                "Custom mode installed and kept across reboots.")
        else:
            self._error("Error", f"Installation failed:\n{result.message}")

    def refresh_remove_button(self):
        installed = persist.installed_connectors()
        self.remove_btn.state(["!disabled"] if installed else ["disabled"])

    def remove_persistent_override(self):
        installed = persist.installed_connectors()
        if not installed:
            return
        conn = envdetect.find_connector(self.env, self.display_var.get())
        output = conn.name if conn else self.display_var.get()
        target = output if output in installed else None
        what = (f"the override for {target}" if target else
                f"all overrides ({', '.join(installed)})")
        if not self._confirm("Remove", f"Remove {what}?"):
            return
        result = self._run_root_script(
            persist.build_uninstall_script(target), "uninstall.sh")
        self.refresh_remove_button()
        if result.cancelled:
            self.status_var.set("Cancelled.")
            return
        if result.ok:
            self._info(
                "Removed",
                "Removed. The mode stays in the list until you reboot or "
                "replug the display.")
            self.status_var.set("Persistent override removed.")
        else:
            self._error("Error", f"Could not remove it:\n{result.message}")

    # -- Test Mode -----------------------------------------------------------

    def test_mode(self):
        try:
            name, ml = self.current_modeline()
        except ValueError as exc:
            self._error("Error", f"Invalid input: {exc}")
            return
        output = self.display_var.get()

        if self.env.session_type == "x11":
            self._test_mode_x11(output, name + "_test", ml)
            return
        if self.env.session_type == "wayland":
            native = self.env.native_method(self.standard_var.get())
            if native == "kwin":
                self._test_mode_kwin(output)
                return
            if native == "sway":
                self._test_mode_modeline(output, ml, "sway")
                return
            if native == "hyprland":
                self._test_mode_modeline(output, ml, "hyprland")
                return
            if native == "wlroots":
                self._test_mode_wlr_randr(output)
                return
        self._test_mode_edid(output, ml)

    def _test_mode_x11(self, output: str, name: str, ml):
        previous = backends.xrandr_current_mode(output)

        res = backends.xrandr("--newmode", name, *ml.xrandr_args())
        if res.returncode != 0 and "already" not in (res.stderr or "").lower():
            self._error("Error", f"xrandr --newmode failed:\n{res.stderr}")
            return

        res = backends.xrandr("--addmode", output, name)
        if res.returncode != 0:
            backends.xrandr("--rmmode", name)
            hint = ""
            if self.env.has_nvidia:
                hint = ("\n\nOn NVIDIA this usually means ModeValidation is "
                        "not relaxed yet: click Apply Configuration first, "
                        "restart X, then test.")
            self._error(
                "Error",
                "xrandr --addmode failed (the driver rejected the mode):\n"
                f"{res.stderr}{hint}")
            return

        res = backends.xrandr("--output", output, "--mode", name)
        if res.returncode != 0:
            backends.xrandr("--delmode", output, name)
            backends.xrandr("--rmmode", name)
            self._error(
                "Error",
                f"Could not switch to the mode:\n{res.stderr}\n\n"
                "'Configure crtc failed' usually means the pixel clock is "
                "over the link or EDID limit. Try CVT-RBv2 or a lower refresh "
                "rate, and check dmesg.")
            return

        def revert():
            if previous:
                backends.xrandr("--output", output, "--mode", previous[0],
                                "--rate", previous[1])
            else:
                backends.xrandr("--output", output, "--auto")
            backends.xrandr("--delmode", output, name)
            backends.xrandr("--rmmode", name)

        self.status_var.set(f"Testing {name} on {output}.")
        self._show_revert_dialog(
            output, revert,
            keep_status="Mode kept for this session. Use Apply Configuration "
                        "to keep it after a restart.",
            message=f"{output} is now running at {ml.hdisplay}x{ml.vdisplay}, "
                    f"{ml.refresh:.3f} Hz.")

    def _test_mode_kwin(self, output: str):
        try:
            width, height, refresh = self.read_inputs()
        except ValueError as exc:
            self._error("Error", f"Invalid input: {exc}")
            return
        state = backends.kwin_state(output)
        if not state:
            self._error("Error",
                        "Could not read the display configuration.")
            return
        previous_id, _ = state

        reduced = self.standard_var.get() != "cvt"
        new_id, err = backends.kwin_add_custom_mode(
            output, width, height, refresh, reduced=reduced)
        if not new_id:
            self._error("Error", f"Could not add the mode:\n{err}")
            return

        ok, msg = backends.kwin_set_mode(output, new_id)
        if not ok:
            backends.kwin_remove_custom_mode(output, width, height, new_id)
            self._error("Error", f"Could not switch to the mode:\n{msg}")
            return

        def revert():
            backends.kwin_set_mode(output, previous_id)
            backends.kwin_remove_custom_mode(output, width, height, new_id)

        self.status_var.set(
            f"Testing {width}x{height} at {refresh:g} Hz on {output}.")
        self._show_revert_dialog(
            output, revert,
            keep_status="Mode kept. KDE saves display settings "
                        "automatically.",
            message=f"{output} is now running at {width}x{height}, "
                    f"{refresh:g} Hz.")

    def _test_mode_modeline(self, output: str, ml, compositor: str):
        try:
            width, height, refresh = self.read_inputs()
            if self.standard_var.get() == "manual":
                width, height = ml.hdisplay, ml.vdisplay
                refresh = round(ml.refresh, 3)
        except ValueError:
            width, height, refresh = ml.hdisplay, ml.vdisplay, round(ml.refresh, 3)

        previous = envdetect.current_mode(self.env, output)
        if compositor == "sway":
            apply_modeline = backends.sway_apply_modeline
            set_mode = backends.sway_set_mode
        else:
            apply_modeline = backends.hyprland_apply_modeline
            set_mode = backends.hyprland_set_mode

        ok, msg = apply_modeline(output, ml.timing_string())
        if not ok:
            self._error(
                "Error",
                f"The compositor rejected the mode:\n{msg}\n\n"
                "The driver may not accept these timings. Check the "
                "compositor log and dmesg.")
            return

        def revert():
            if previous:
                pw, ph, pr = previous
                set_mode(output, pw, ph, pr)

        self.status_var.set(
            f"Testing {width}x{height} at {refresh:g} Hz on {output}.")
        self._show_revert_dialog(
            output, revert,
            keep_status="Mode applied for this session. To keep it "
                        "permanently, add the line from the preview to your "
                        "compositor config file.",
            message=f"{output} is now running at {width}x{height}, "
                    f"{refresh:g} Hz.")

    def _test_mode_wlr_randr(self, output: str):
        try:
            width, height, refresh = self.read_inputs()
        except ValueError as exc:
            self._error("Error", f"Invalid input: {exc}")
            return
        previous = envdetect.current_mode(self.env, output)
        res = backends.run(["wlr-randr", "--output", output, "--custom-mode",
                            f"{width}x{height}@{refresh:g}Hz"])
        if res.returncode != 0:
            self._error(
                "Error",
                f"The compositor rejected the mode:\n"
                f"{(res.stderr or res.stdout).strip()}\n\n"
                "Only CVT full-blanking timings are supported on this route; "
                "use an EDID override for exact timings.")
            return

        def revert():
            if previous:
                backends.set_mode(self.env, output, *previous)

        self.status_var.set(
            f"Testing {width}x{height} at {refresh:g} Hz on {output}.")
        self._show_revert_dialog(
            output, revert,
            keep_status="Mode applied for this session. Add the line from "
                        "the preview to your compositor config to keep it.",
            message=f"{output} is now running at {width}x{height}, "
                    f"{refresh:g} Hz.")

    def _show_revert_dialog(self, output: str, on_revert, keep_status: str,
                            on_keep=None, message: str | None = None):
        tk, ttk = self.tk, self.ttk
        dialog = tk.Toplevel(self.root)
        dialog.title("Testing mode")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        dialog.grab_set()
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)

        remaining = tk.IntVar(value=TEST_REVERT_SECONDS)
        label = ttk.Label(dialog, justify="center", wraplength=460, text="")
        label.pack(padx=16, pady=12)

        state = {"done": False}

        def revert():
            if state["done"]:
                return
            state["done"] = True
            on_revert()
            dialog.destroy()
            self.status_var.set("Reverted to the previous mode.")

        def keep():
            if state["done"]:
                return
            state["done"] = True
            if on_keep:
                on_keep()
            dialog.destroy()
            self.status_var.set(keep_status)

        head = message or f"Testing new mode on {output}."

        def tick():
            if state["done"]:
                return
            seconds = remaining.get()
            label.config(
                text=f"{head}\n\nReverting in {seconds} seconds.\n"
                     "Press Enter or click Keep to keep it.")
            if seconds <= 0:
                revert()
                return
            remaining.set(seconds - 1)
            dialog.after(1000, tick)

        buttons = ttk.Frame(dialog)
        buttons.pack(pady=(0, 12))
        keep_btn = ttk.Button(buttons, text="Keep", command=keep)
        keep_btn.pack(side="left", padx=8)
        ttk.Button(buttons, text="Revert now", command=revert).pack(
            side="left", padx=8)
        dialog.bind("<Return>", lambda _e: keep())
        keep_btn.focus_set()
        tick()
        _center_over_parent(dialog, self.root)

    # -- Apply / Remove (X11 and Wayland) ------------------------------------

    def apply_configuration(self):
        if self.env.session_type != "x11":
            if not self.use_edid_method():
                if self.env.compositor == "kwin":
                    self._info(
                        "Wayland",
                        "Use Test Mode to apply the mode. If you keep it,\n"
                        "KDE saves it automatically.")
                else:
                    self._info(
                        "Wayland",
                        "Use Test Mode to apply the mode now. To keep it\n"
                        "permanently, add the line from the preview to your\n"
                        "compositor config file.")
                return
            try:
                _name, ml = self.current_modeline()
            except ValueError as exc:
                self._error("Error", f"Invalid input: {exc}")
                return
            self._apply_edid_override(self.display_var.get(), ml)
            return

        try:
            name, ml = self.current_modeline()
        except ValueError as exc:
            self._error("Error", f"Invalid input: {exc}")
            return
        output = self.display_var.get()

        edid_bin = None
        custom_edid_path = None
        if self._nvidia_x11 and self.nvidia_customedid.get():
            try:
                edid = self._edid_for_output(output)
                edid.add_mode(ml)
                edid_bin = edid.to_bytes()
                custom_edid_path = preview.CUSTOM_EDID_PATH.format(
                    output=output)
            except EdidError as err:
                if not self._confirm(
                        "CustomEDID unavailable",
                        f"Could not build a patched EDID:\n{err}\n\n"
                        "Continue with ModeValidation only?"):
                    return
                self.nvidia_customedid.set(False)

        config = preview.build_xorg_config(
            output, name, ml, nvidia=self._nvidia_x11,
            relax_validation=bool(self.relax_validation.get()),
            custom_edid_path=custom_edid_path)

        if not self._confirm(
                "Apply configuration",
                f"Write the configuration for {name} to "
                f"{preview.XORG_CONF_PATH}"
                + (f" and the patched EDID to {custom_edid_path}."
                   if custom_edid_path else ".")
                + "\n\nThe new mode becomes available after restarting X "
                  "(log out and back in)."):
            return

        workdir = tempfile.mkdtemp(prefix="modelab-x11-")
        try:
            os.chmod(workdir, 0o755)
            conf_path = os.path.join(workdir, "xorg.conf")
            with open(conf_path, "w") as f:
                f.write(config)
            os.chmod(conf_path, 0o644)
            staged_edid = os.path.join(workdir, "customedid.bin")
            if edid_bin is not None:
                with open(staged_edid, "wb") as f:
                    f.write(edid_bin)
                os.chmod(staged_edid, 0o644)
            script = preview.build_x11_apply_script(
                config, custom_edid=edid_bin,
                custom_edid_path=custom_edid_path,
                staged_conf=conf_path, staged_edid=staged_edid)
            script_path = os.path.join(workdir, "apply.sh")
            with open(script_path, "w") as f:
                f.write(script)
            os.chmod(script_path, 0o755)
            result = privileged.run_as_root(
                ["/bin/bash", script_path],
                ask_password=self._ask_password)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        if result.cancelled:
            self.status_var.set("Cancelled.")
        elif result.ok:
            extra = (f"\nPatched EDID: {custom_edid_path}"
                     if custom_edid_path else "")
            self._info(
                "Success",
                "Configuration saved to "
                f"{preview.XORG_CONF_PATH}.{extra}\n\n"
                "The new mode will be available after you restart X\n"
                "(log out and back in). To undo, delete that file"
                + (" and the patched EDID." if custom_edid_path else "."))
            self.status_var.set("Configuration applied successfully.")
        else:
            self._error("Error",
                        f"Failed to apply configuration:\n{result.message}")
            self.status_var.set("Error: failed to apply configuration")

    # -- KWin stretch --------------------------------------------------------

    def refresh_stretch_status(self):
        if self.env.compositor != "kwin":
            return
        saved = stretch.persistent_value()
        if saved:
            self.stretch_revert_btn.pack(side="left", padx=(6, 0))
            self.stretch_status_var.set(
                f"Saved for future logins: {saved}. Apply takes effect now "
                "(patches the running KWin) and is also kept at every login. "
                "Turn off + forget disables it and removes the saved setting.")
        else:
            self.stretch_revert_btn.pack_forget()
            self.stretch_status_var.set(
                "Apply takes effect immediately (needs root), but is lost "
                "when you log out unless you keep it.")

    def _run_stretch_script(self, script: str):
        return self._run_root_script(
            script, "stretch-live.py",
            interpreter=self._python_interpreter())

    def revert_stretch(self):
        result = self._run_stretch_script(stretch.build_live_unpatch_script())
        if result.cancelled:
            self.status_var.set("Cancelled.")
            return
        stretch.remove_persistent()
        self.stretch_mode_var.set("off")
        self.refresh_stretch_status()
        self.status_var.set(
            "Stretch turned off and the saved setting removed." if result.ok
            else "Saved setting removed; could not change the live session: "
                 + result.message)

    def apply_stretch(self):
        value = self.stretch_mode_var.get()
        result = self._run_stretch_script(
            stretch.build_live_patch_script(
                "off" if value == "off" else value))
        if result.cancelled:
            self.status_var.set("Cancelled.")
            return
        if not result.ok:
            self._error(
                "Error",
                f"Could not apply the live stretch:\n{result.message}\n\n"
                "This patches the running KWin and needs root. If KWin was "
                "updated the signature may need refreshing.")
            return

        if value == "off":
            stretch.remove_persistent()
            self.refresh_stretch_status()
            self.status_var.set("Stretch turned off.")
            return

        self.status_var.set(
            "Stretch is active now. Set a smaller resolution and it will "
            "fill the screen.")
        keep = self._confirm(
            "Keep the setting?",
            "Keep this scaling setting for future logins?\n\n"
            "It will be lost when you log out if you don't. Keeping writes "
            "it to ~/.config/environment.d/modelab-stretch.conf so it "
            "applies at every login.")
        if keep:
            stretch.write_persistent(value.upper())
            self.status_var.set(
                "Stretch active now and kept for future logins.")
        else:
            stretch.remove_persistent()
        self.refresh_stretch_status()


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------

def self_test() -> int:
    """Build the whole interface once, check it, and exit."""
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    app = ModeLabApp(root)
    root.update_idletasks()
    preview_text = app.preview_text.get("1.0", "end").strip()
    assert preview_text, "the preview is empty"
    assert app.displays, "no displays were listed"
    for standard in timings.STANDARDS:
        app.standard_var.set(standard)
        app.generate_preview()
        root.update_idletasks()
        text = app.preview_text.get("1.0", "end")
        assert text.strip(), f"empty preview for {standard}"
        assert "Modeline" in text or "xrandr" in text or "kscreen" in text \
            or "swaymsg" in text or "hypr" in text or "wlr-randr" in text \
            or "edid_override" in text, f"unexpected preview for {standard}"
        assert app.method_hint_var.get(), f"no method hint for {standard}"
    # Manual modelines are exercised through the same preview path.
    app.standard_var.set("manual")
    app._on_standard_change()
    ml = timings.calc(1920, 1080, 60, "cvt-rb2")
    app.modeline_var.set(ml.timing_string())
    app.generate_preview()
    text = app.preview_text.get("1.0", "end")
    assert "(manual modeline)" in text, "manual modeline not reflected"
    app.standard_var.set("cvt-rb2")
    app._on_standard_change()
    root.destroy()
    print(f"self-test passed: {app.env.session_type} session, "
          f"{app.env.compositor}, displays: {', '.join(app.displays)}")
    return 0


def main() -> int:
    import tkinter as tk
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Cannot open a display for the GUI: {exc}", file=sys.stderr)
        print("Use the command line instead: modelab --help", file=sys.stderr)
        return 1
    ModeLabApp(root)
    root.mainloop()
    return 0
