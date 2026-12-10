"""micchain GUI - microphone -> VST3 chain -> virtual audio cable (VB-Cable).

Tkinter front end (part of the standard library) around the engine in main.py:
device selection, 10 ms buffer, plugin chain, all local. This is the only entry
point of the app.
"""

from __future__ import annotations

import ctypes
import inspect
import itertools
import logging
import queue
import threading
import time
import tkinter as tk
import webbrowser
from contextlib import ExitStack, suppress
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

import minihost

import main as core
import windows_audio
from hotkey import HotkeyListener
from win32_ui import (
    ICON_BIG,
    ICON_SMALL,
    SM_CXICON,
    SM_CXSMICON,
    SM_CYICON,
    SM_CYSMICON,
    WM_SETICON,
    acquire_single_instance,
    autostart_enabled,
    enable_dpi_awareness,
    load_hicon,
    load_icon_frame,
    refresh_autostart,
    run_elevated,
    set_autostart,
    system_dpi,
    system_metric,
    tray_pixels,
    window_dpi,
)

try:  # tray is optional: without it the window simply quits on close
    import pystray
    from PIL import Image as PilImage
except Exception:  # noqa: BLE001
    pystray = None  # type: ignore[assignment]
    PilImage = None  # type: ignore[assignment]

APP_TITLE = "micchain"
APP_ID = "micchain.app"          # groups the taskbar button under our own icon
ICON_PATH = core.ROOT / "assets" / "micchain.ico"
NORMAL_FG = "#1a1a1a"
OK_FG = "#137333"
BAD_FG = "#b3261e"
MAX_LOG_LINES = 2000        # the window keeps this many lines, the file rotates

EVENT_POLL_MS = 100         # how often Tk drains the event queue
START_DELAY_MS = 150        # let the window appear before anything heavy happens
RESTART_DEBOUNCE_MS = 250   # chain edits in quick succession restart once
SAVE_DEBOUNCE_MS = 400      # dragging the gain must not rewrite config.json per pixel
STATUS_RESTORE_MS = 1000    # lifetime of the "Settings saved" confirmation
POLL_S = 0.25               # engine/monitor watch tick
DEVICE_DEAD_AFTER_S = 2.0   # a device silent for this long has closed itself

GUIDE_TEXT = """
micchain - plugin and cable setup

1. Virtual cable (VB-Cable)
   micchain sends the processed microphone into a playback device and the other
   side records it back. That needs VB-Cable installed once, and the official
   installer already ships in this folder (cable/):
     * Preferences -> "Install VB-Cable..." (asks for administrator rights)
       or run cable\\VB-Cable\\VBCABLE_Setup_x64.exe as administrator yourself
     * REBOOT when the installer finishes
   After the reboot the device list shows two new entries:
     CABLE Input  (playback) - micchain writes here
     CABLE Output (capture)  - OBS/Discord/Zoom read here

2. The three plugins
   They are already in the repository (plugins/), their release archives are in
   downloads/, so a fresh copy runs without downloading anything. Nothing is
   installed system-wide. Preferences -> "Download the 3 plugins" re-unpacks or
   updates them from those archives (SHA256-checked, network only if an archive
   is missing).
     RNNoise   neural noise suppression, reports 30 ms latency, needs 48 kHz
     DeeGain   trim -20..+20 dB, 0 samples latency, drives the Gain slider
     elNoise   Speex + RNNoise + RNNoise Lite, mono by default, 10 ms latency
   Use one noise suppressor at a time: two in series cost CPU and smear the
   voice. elNoise is installed but deliberately not in the chain - add it with
   "Add bundled..." and remove RNNoise if you prefer it, or pick its Method.

3. Adding a plugin
   "Add bundled..." lists what is already in plugins/.
   "Add file..." picks a single-file .vst3, "Add folder..." a .vst3 bundle.
   Order in the list is processing order. Double-click a row for parameters.

4. If there is no sound
   * Windows Settings > Privacy & security > Microphone: allow desktop apps.
   * Sound panel > Recording: the microphone must not be muted or at 0 level.
   * Sound > Recording > Properties > Advanced: set 48000 Hz (RNNoise needs it).
   * In OBS/Discord pick the microphone "CABLE Output (VB-Audio Virtual Cable)".
   * Preferences -> "Monitor microphone" plays the result on your speakers, so
     you can hear what the other side gets.
   * Preferences -> "Mute microphone" (Ctrl+Alt+M) silences the cable without
     stopping the stream.

5. If your voice is heard twice while screen sharing
   The cable is a playback device, so Discord's "share computer audio" can pick
   it up on top of the microphone. Turn off audio sharing, or share the sound of
   a single application instead of "all apps".
"""

_PAD = {"padx": 8, "pady": 4}


# --------------------------------------------------------------------------- #
# Audio stream helpers (shared by the engine and the monitor tap)
# --------------------------------------------------------------------------- #
def _open_device(
    stack: ExitStack,
    chain: Any,
    capture_index: int,
    playback_index: int,
    sample_rate: float,
    buffer_frames: int,
) -> Any:
    return stack.enter_context(minihost.AudioDevice(
        chain, sample_rate=sample_rate, buffer_frames=buffer_frames, capture=True,
        capture_device_index=capture_index, playback_device_index=playback_index,
    ))


def _watch(device: Any, stop_event: threading.Event, message: str) -> None:
    """Block until stop(); fail when the device closed itself."""
    started = time.monotonic()
    while not stop_event.wait(POLL_S):
        if not device.is_playing and time.monotonic() - started > DEVICE_DEAD_AFTER_S:
            raise RuntimeError(message)


# --------------------------------------------------------------------------- #
# Tray icon
# --------------------------------------------------------------------------- #
def _is_noise_suppressor(path: str) -> bool:
    name = Path(path).name.casefold()
    return any(word in name for word in ("noise", "speex", "denois", "suppress"))


def tray_hook_supported() -> bool:
    """True when this pystray builds its HICON through _assert_icon_handle.

    Checked statically instead of after the tray thread starts: probing a fresh
    Icon races with its own thread and would sometimes see no handle yet."""
    if pystray is None:
        return False
    try:
        source = inspect.getsource(pystray.Icon)
    except Exception:  # noqa: BLE001 - frozen or unavailable source
        return False
    return "_assert_icon_handle" in source and "LR_DEFAULTSIZE" in source


if pystray is not None:
    class TrayIcon(pystray.Icon):
        """Tray icon that uses the same pixels as the taskbar button.

        pystray serialises the PIL image to a temporary .ico and loads it with
        LR_DEFAULTSIZE, so Windows always hands it a 32 px HICON - a 16 px frame
        is upscaled on the way, which made the tray icon softer and fatter than
        the taskbar one. Loading the frame the notification area actually draws
        keeps both identical."""

        def _assert_icon_handle(self) -> None:  # pystray's own hook, see _show()
            if getattr(self, "_icon_handle", None):
                return
            px = tray_pixels()
            handle = load_hicon(ICON_PATH, px, px)
            if handle is None:
                super()._assert_icon_handle()
                return
            self._icon_handle = handle
            logging.getLogger("micchain").debug("Tray HICON loaded: %d px", px)
else:
    TrayIcon = None  # type: ignore[assignment,misc]


# --------------------------------------------------------------------------- #
# Engine thread
# --------------------------------------------------------------------------- #
class Engine(threading.Thread):
    """Keeps plugins, chain and audio device open until stop()."""

    # Every engine gets an id: a replaced engine keeps posting its final
    # "stopped" event, and without the id that stale event would reset the
    # buttons of the engine that replaced it.
    _uids = itertools.count(1)

    def __init__(self, cfg: dict[str, Any], events: queue.Queue) -> None:
        super().__init__(daemon=True, name="micchain-engine")
        self.uid = next(Engine._uids)
        self.cfg = cfg
        self.events = events
        self._stop_event = threading.Event()
        self.device: Any = None
        self.plugins: list[Any] = []
        self.gain_slot: int | None = None
        self.gain_param: int | None = None

    def stop(self) -> None:
        self._stop_event.set()

    def set_param(self, slot: int, name: str, text: str) -> bool:
        """Change one parameter of the running chain.

        minihost queues the change lock-free and the audio thread applies it at
        the next block, so this is safe from the UI thread and takes effect
        without restarting the stream. True when the value was queued."""
        device = self.device
        if device is None or not 0 <= slot < len(self.plugins):
            return False
        try:
            plugin = self.plugins[slot]
            index = plugin.find_param(name)
            device.send_param(index, core.param_from_value(plugin, index, text), slot)
            return True
        except Exception:  # noqa: BLE001 - unknown name, queue full, device closing
            return False

    def set_gain(self, db: float) -> bool:
        """Move the trim of a running chain (same lock-free path as set_param)."""
        device = self.device
        if device is None or self.gain_slot is None or self.gain_param is None:
            return False
        try:
            device.send_param(self.gain_param, core.db_to_param(db), self.gain_slot)
            return True
        except Exception:  # noqa: BLE001 - queue full or device closing
            return False

    def _bind_gain(self, plugins: list[Any]) -> None:
        """Hand the window a way to move the gain while the stream runs."""
        slot = core.gain_plugin_index(self.cfg)
        if slot is None or slot >= len(plugins):
            return
        with suppress(Exception):  # plugin without a Gain parameter
            self.gain_param = plugins[slot].find_param("Gain")
            self.gain_slot = slot

    def run(self) -> None:
        try:
            capture_index, playback_index, capture_name, playback_name = core.resolve_devices(self.cfg)

            sample_rate = float(self.cfg.get("sample_rate", 48000))
            buffer_frames = int(self.cfg.get("buffer_frames", 480))

            with ExitStack() as stack:
                plugins = core.build_plugins(self.cfg, stack, sample_rate, buffer_frames)
                chain = stack.enter_context(minihost.PluginChain(plugins))
                device = _open_device(stack, chain, capture_index, playback_index,
                                      sample_rate, buffer_frames)
                self._bind_gain(plugins)
                self.plugins = plugins
                self.device = device

                ms = 1000.0 * device.buffer_frames / max(device.sample_rate, 1.0)
                self.events.put((
                    "running",
                    f"Running: {capture_name} -> {playback_name} | "
                    f"{device.sample_rate:.0f} Hz, buffer {device.buffer_frames} "
                    f"({ms:.1f} ms), {device.channels} channels",
                    self.uid,
                ))
                _watch(device, self._stop_event,
                       "audio device closed itself (see logs/micchain.log)")
        except BaseException as exc:  # noqa: BLE001 - context managers may raise BaseException too
            self.events.put(("error", str(exc) or exc.__class__.__name__, self.uid))
        finally:
            self.device = None
            self.plugins = []
            self.gain_slot = None
            self.gain_param = None
            self.events.put(("stopped", "", self.uid))


# --------------------------------------------------------------------------- #
# Monitor: hear the processed result while it goes to the cable
# --------------------------------------------------------------------------- #
class Monitor(threading.Thread):
    """Tap CABLE Output and play it on the speakers.

    A separate device with its own chain: minihost fixes one chain per device,
    so monitoring cannot share the main stream. It taps the cable *after* the
    effects, which is exactly what the other side hears."""

    def __init__(self, events: queue.Queue, sample_rate: float, buffer_frames: int) -> None:
        super().__init__(daemon=True, name="micchain-monitor")
        self.events = events
        self.sample_rate = sample_rate
        self.buffer_frames = buffer_frames
        self._stop_event = threading.Event()

    def stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        try:
            devices = core.monitor_devices()
            if devices is None:
                raise RuntimeError("no CABLE Output / speakers pair to monitor")
            capture_index, playback_index = devices

            passthrough = core.passthrough_plugin()
            if passthrough is None:
                raise RuntimeError("monitoring needs DeeGain.vst3 (zero-latency pass-through)")

            with ExitStack() as stack:
                plugin = stack.enter_context(
                    minihost.Plugin(str(passthrough), sample_rate=self.sample_rate,
                                    max_block_size=max(self.buffer_frames, 2048))
                )
                with suppress(Exception):  # still usable as pass-through
                    plugin.set_param(plugin.find_param("Gain"), core.db_to_param(0.0))
                chain = stack.enter_context(minihost.PluginChain([plugin]))
                device = _open_device(stack, chain, capture_index, playback_index,
                                      self.sample_rate, self.buffer_frames)
                self.events.put(("monitor", "on", None))
                _watch(device, self._stop_event, "monitor device closed itself")
        except BaseException as exc:  # noqa: BLE001
            self.events.put(("monitor", f"error: {exc}", None))
        finally:
            self.events.put(("monitor", "off", None))


# --------------------------------------------------------------------------- #
# Window
# --------------------------------------------------------------------------- #
class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_TITLE)

        self.cfg = core.load_config()
        self.events: queue.Queue = queue.Queue()
        self.engine: Engine | None = None
        self.monitor: Monitor | None = None
        self.tray: Any = None
        self._tray_hint_shown = False
        self._icons: list[int] = []
        self._syncing_gain = False
        self._restart_id: str | None = None
        self._save_id: str | None = None
        self._status_id: str | None = None
        self._status_before_save: tuple[str, str] | None = None
        self._restarting = False
        self._capture_devs: list[dict[str, Any]] = []
        self._playback_devs: list[dict[str, Any]] = []
        self._muted = False
        self._mute_owned = False
        self._endpoint = windows_audio.EndpointControl()
        self._endpoint_name = ""
        self._hotkey: HotkeyListener | None = None
        self._downloading = False
        self._plugins_failed = False
        self._restart_after_install = False

        self._build_menu()
        self._build_ui()
        self._install_log_bridge()
        if refresh_autostart():
            self._log("Autostart entry updated to this folder.")
        self._refresh_devices(keep_selection=True)   # honour devices saved in config.json
        self._refresh_plugin_list()
        self._apply_window_icon()
        self._setup_tray()
        self._fit_window()

        self.bind("<Unmap>", self._on_unmap)
        self._closing = False
        self._start_hotkey()
        self._after_id: str | None = self.after(EVENT_POLL_MS, self._drain_events)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        # The app is a background audio route, not a dialog: run as soon as the
        # window exists, no Start press needed.
        self.after(START_DELAY_MS, self._autostart)

    # ---------------------------------------------------------------- UI ----
    def _build_menu(self) -> None:
        """Menu bar. Everything that is a setting or a one-off action lives here
        instead of eating window space."""
        self.monitor_var = tk.BooleanVar(value=bool(self.cfg.get("monitor", False)))
        self.mute_var = tk.BooleanVar(value=False)

        menubar = tk.Menu(self)
        prefs = tk.Menu(menubar, tearoff=False)
        prefs.add_checkbutton(
            label="Monitor microphone (hear the result)",
            variable=self.monitor_var,
            command=self._toggle_monitor,
        )
        prefs.add_checkbutton(
            label="Mute microphone (Ctrl+Alt+M)",
            variable=self.mute_var,
            command=self._toggle_mute,
            state="normal" if windows_audio.AVAILABLE else "disabled",
        )
        self.autostart_var = tk.BooleanVar(value=autostart_enabled())
        prefs.add_checkbutton(
            label="Start with Windows (autostart)",
            variable=self.autostart_var,
            command=self._toggle_autostart,
        )
        prefs.add_separator()
        for source in core.PLUGIN_SOURCES:
            prefs.add_command(
                label=f"{source['name']} page",
                command=lambda s=source: self._open_page(s["page"]),
            )
        prefs.add_command(label="VB-Cable page",
                          command=lambda: self._open_page(core.CABLE_PAGE))
        prefs.add_separator()
        prefs.add_command(label="Install VB-Cable...",
                          command=self._install_cable)
        prefs.add_command(label="Download the 3 plugins",
                          command=self._download_plugins)
        prefs.add_command(label="Plugin install guide...",
                          command=self._open_guide)
        prefs.add_separator()
        prefs.add_command(label="Exit", command=self._quit)

        menubar.add_cascade(label="Preferences", menu=prefs)
        self.configure(menu=menubar)

    def _build_ui(self) -> None:
        root = ttk.Frame(self, padding=10)
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)   # the only content column: must stretch

        self._build_audio(root)      # row 0
        self._build_chain(root)      # row 1, the part that grows
        self._build_controls(root)   # row 2 + status row 3
        self._build_log(root)        # rows 4 and 5

    def _build_audio(self, root: ttk.Frame) -> None:
        devices = ttk.LabelFrame(root, text="Audio", padding=8)
        devices.grid(row=0, column=0, sticky="ew", **_PAD)
        devices.columnconfigure(1, weight=1)

        ttk.Label(devices, text="Input (microphone):").grid(row=0, column=0, sticky="w", pady=2)
        self.capture_box = ttk.Combobox(devices, state="readonly")
        self.capture_box.grid(row=0, column=1, sticky="ew", padx=(6, 6), pady=2)
        self.capture_box.bind("<<ComboboxSelected>>", lambda _e: self._on_route_changed())

        ttk.Label(devices, text="Output (cable):").grid(row=1, column=0, sticky="w", pady=2)
        self.playback_box = ttk.Combobox(devices, state="readonly")
        self.playback_box.grid(row=1, column=1, sticky="ew", padx=(6, 6), pady=2)
        self.playback_box.bind("<<ComboboxSelected>>", lambda _e: self._on_route_changed())

        self.cable_hint = ttk.Label(devices, text="", foreground=BAD_FG)
        self.cable_hint.grid(row=2, column=1, sticky="w", padx=(6, 6))

        ttk.Button(devices, text="Refresh", command=self._refresh_devices).grid(
            row=0, column=2, rowspan=2, padx=(0, 0), sticky="ns"
        )

        ttk.Label(devices, text="Buffer:").grid(row=3, column=0, sticky="w", pady=(6, 0))
        buffer_row = ttk.Frame(devices)
        buffer_row.grid(row=3, column=1, sticky="w", padx=(6, 6), pady=(6, 0))
        self.buffer_box = ttk.Combobox(
            buffer_row, state="readonly", width=8, values=("240", "480", "960", "1920")
        )
        self.buffer_box.pack(side="left")
        ttk.Label(buffer_row, text="samples @ 48 kHz (480 = 10 ms)").pack(side="left", padx=(8, 0))
        self.buffer_box.bind("<<ComboboxSelected>>", lambda _e: self._on_route_changed())

        ttk.Label(devices, text="Gain:").grid(row=4, column=0, sticky="w", pady=(6, 0))
        gain_row = ttk.Frame(devices)
        gain_row.grid(row=4, column=1, columnspan=2, sticky="ew", padx=(6, 6), pady=(6, 0))
        self.gain_var = tk.DoubleVar(value=0.0)
        self.gain_scale = ttk.Scale(
            gain_row, from_=core.GAIN_MIN_DB, to=core.GAIN_MAX_DB,
            variable=self.gain_var, length=240,
        )
        self.gain_scale.pack(side="left")
        self.gain_label = ttk.Label(gain_row, text="", width=8)
        self.gain_label.pack(side="left", padx=(8, 0))
        self.gain_hint = ttk.Label(gain_row, text="", foreground=BAD_FG)
        self.gain_hint.pack(side="left", padx=(8, 0))
        # A trace covers both dragging and programmatic updates (loading the
        # config, resetting); Scale's own command only fires on user input.
        self.gain_var.trace_add("write", lambda *_: self._on_gain(str(self.gain_var.get())))

    def _build_chain(self, root: ttk.Frame) -> None:
        plugins = ttk.LabelFrame(root, text="Plugin chain (VST3)", padding=8)
        plugins.grid(row=1, column=0, sticky="nsew", **_PAD)
        plugins.columnconfigure(0, weight=1)
        plugins.rowconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        self.plugin_list = tk.Listbox(plugins, height=6, width=1, activestyle="dotbox",
                                     exportselection=False)
        self.plugin_list.grid(row=0, column=0, sticky="nsew")
        self.plugin_list.bind("<Double-Button-1>", lambda _e: self._edit_params())
        scroll = ttk.Scrollbar(plugins, orient="vertical", command=self.plugin_list.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        self.plugin_list.configure(yscrollcommand=scroll.set)

        # Horizontal toolbar instead of a fixed-width button column: it fits any
        # window width and never gets clipped on the right edge.
        toolbar = ttk.Frame(plugins)
        toolbar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))

        # Bundled plugins get a menu: they are already on disk, so there is no
        # reason to make the user hunt for the folder in a file dialog.
        self.bundled_btn = ttk.Menubutton(toolbar, text="Add bundled...")
        self.bundled_menu = tk.Menu(self.bundled_btn, tearoff=False)
        self.bundled_btn.configure(menu=self.bundled_menu)
        self.bundled_btn.pack(side="left", padx=(0, 6))

        for text, cmd in (
            ("Add file...", self._add_plugin_file),
            ("Add folder...", self._add_plugin_dir),
            ("Parameters...", self._edit_params),
            ("Up", lambda: self._move_plugin(-1)),
            ("Down", lambda: self._move_plugin(1)),
            ("Remove", self._remove_plugin),
        ):
            ttk.Button(toolbar, text=text, command=cmd).pack(side="left", padx=(0, 6))

        ttk.Label(plugins, text="Double-click a plugin to edit its parameters.").grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )

    def _build_controls(self, root: ttk.Frame) -> None:
        controls = ttk.Frame(root)
        controls.grid(row=2, column=0, sticky="ew", **_PAD)
        controls.columnconfigure(2, weight=1)

        self.start_btn = ttk.Button(controls, text="Start", command=self._start)
        self.start_btn.grid(row=0, column=0, padx=(0, 6))
        self.stop_btn = ttk.Button(controls, text="Stop", command=self._stop, state="disabled")
        self.stop_btn.grid(row=0, column=1, padx=(0, 12))
        ttk.Button(controls, text="Save settings", command=self._save).grid(row=0, column=2, sticky="e")

        self.status = ttk.Label(root, text="Stopped", foreground=BAD_FG, font=("", 10, "bold"))
        self.status.grid(row=3, column=0, sticky="w", padx=8)

    def _build_log(self, root: ttk.Frame) -> None:
        logs = ttk.LabelFrame(root, text="Log", padding=8)
        logs.grid(row=4, column=0, sticky="nsew", **_PAD)
        logs.columnconfigure(0, weight=1)
        logs.rowconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)

        self.log_text = tk.Text(logs, height=8, width=1, wrap="word", state="disabled")
        self.log_text.grid(row=0, column=0, sticky="nsew")
        log_scroll = ttk.Scrollbar(logs, orient="vertical", command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky="ns")
        self.log_text.configure(yscrollcommand=log_scroll.set)

        ttk.Label(
            root,
            text="In OBS/Discord select the microphone 'CABLE Output (VB-Audio Virtual Cable)'.",
            foreground="#555555",
        ).grid(row=5, column=0, sticky="w", padx=8, pady=(0, 6))

    def _center_over_parent(self, window: tk.Toplevel, vertical_divisor: int = 3) -> None:
        """Place a dialog over this window and make it modal."""
        window.update_idletasks()
        window.geometry(
            f"+{self.winfo_rootx() + (self.winfo_width() - window.winfo_width()) // 2}"
            f"+{self.winfo_rooty() + (self.winfo_height() - window.winfo_height()) // vertical_divisor}"
        )
        window.grab_set()

    def _fit_window(self) -> None:
        """Initial size from the actual layout, and a minimum size that never clips."""
        self.update_idletasks()
        req_w = self.winfo_reqwidth()
        req_h = self.winfo_reqheight()
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()

        width = min(max(req_w + 60, 860), max(screen_w - 80, req_w))
        height = min(max(req_h + 60, 700), max(screen_h - 140, req_h))
        self.geometry(f"{width}x{height}")
        self.minsize(min(req_w, width), min(req_h, height))
        self._log(f"Layout: requested {req_w}x{req_h}, window {width}x{height}")

    def _install_log_bridge(self) -> None:
        handler = logging.Handler()

        def emit(record: logging.LogRecord) -> None:
            self.events.put(("log", record.getMessage(), None))

        handler.emit = emit  # type: ignore[method-assign]
        handler.setLevel(logging.INFO)

        logger = logging.getLogger("micchain")
        logger.setLevel(logging.INFO)
        logger.addHandler(handler)

    # --------------------------------------------------------- icon & tray ---
    def _apply_window_icon(self) -> None:
        if not ICON_PATH.exists():
            self._log(f"Icon not found: {ICON_PATH}")
            return
        try:
            self.iconbitmap(str(ICON_PATH))          # this window
            self.iconbitmap(default=str(ICON_PATH))  # and future toplevels/dialogs
        except tk.TclError as exc:
            self._log(f"Could not set the window icon: {exc}")
        self._set_window_icons()

    def _set_window_icons(self) -> None:
        """Give the window HICONs of the exact size this DPI needs.

        Tk loads the icon once at the default size and the taskbar rescales it,
        which is what made the button look soapy at 125/150% scaling."""
        if self._icons or not ICON_PATH.exists():
            return
        try:
            user32 = ctypes.windll.user32
            user32.GetParent.restype = ctypes.c_void_p
            user32.SendMessageW.restype = ctypes.c_void_p
            user32.SendMessageW.argtypes = [
                ctypes.c_void_p, ctypes.c_uint, ctypes.c_size_t, ctypes.c_size_t,
            ]
            hwnd = int(user32.GetParent(ctypes.c_void_p(self.winfo_id())) or 0)
        except Exception:  # noqa: BLE001 - keep the Tk icon then
            return
        if not hwnd:
            return

        dpi = window_dpi(hwnd)
        for which, cx_metric, cy_metric in (
            (ICON_SMALL, SM_CXSMICON, SM_CYSMICON),   # taskbar / title bar
            (ICON_BIG, SM_CXICON, SM_CYICON),         # Alt+Tab
        ):
            handle = load_hicon(ICON_PATH, system_metric(cx_metric, dpi),
                                system_metric(cy_metric, dpi))
            if handle is None:
                continue
            with suppress(Exception):
                user32.SendMessageW(ctypes.c_void_p(hwnd), WM_SETICON, which, handle)
                self._icons.append(handle)
        if self._icons:
            self._log(f"Window icon: {system_metric(SM_CXSMICON, dpi)} px @ {dpi} DPI")

    def _setup_tray(self) -> None:
        if pystray is None or PilImage is None:
            self._log("Tray unavailable (install pystray and pillow) - closing the window quits.")
            return

        px = tray_pixels()
        # Fallback image for a pystray that does not route through the hook: it
        # loads with LR_DEFAULTSIZE, so it needs the larger taskbar frame.
        fallback_px = system_metric(SM_CXICON, system_dpi())
        image = load_icon_frame(ICON_PATH, fallback_px) if ICON_PATH.exists() else None
        if image is None:
            self._log(f"Could not load the tray icon: {ICON_PATH}")
            image = PilImage.new("RGBA", (fallback_px, fallback_px), (26, 28, 34, 255))

        menu = pystray.Menu(
            pystray.MenuItem("Show micchain",
                             lambda *_: self.events.put(("show", "", None)), default=True),
            pystray.MenuItem(
                "Mute microphone",
                lambda *_: self.events.put(("toggle_mute", "", None)),
                checked=lambda _item: self._muted,
                enabled=windows_audio.AVAILABLE,
            ),
            pystray.MenuItem("Exit", lambda *_: self.events.put(("quit", "", None))),
        )
        if TrayIcon is not None and tray_hook_supported():
            factory: Any = TrayIcon
            self._log(f"Tray icon: {px} px, same frame as the taskbar.")
        else:
            factory = pystray.Icon
            self._log(f"Tray icon: {fallback_px} px (this pystray has no size hook).")
        try:
            self.tray = factory("micchain", image, "micchain - stopped", menu)
            self.tray.run_detached()
        except Exception as exc:  # noqa: BLE001
            self.tray = None
            self._log(f"Could not create the tray icon: {exc}")

    def _set_tray_title(self, text: str) -> None:
        if self.tray is None:
            return
        with suppress(Exception):
            self.tray.title = text

    # -------------------------------------------------------------- mute ---
    def _start_hotkey(self) -> None:
        if not windows_audio.AVAILABLE:
            self._log("Mute needs pycaw - run setup.bat to install it.")
            return
        self._hotkey = HotkeyListener(self.events)
        self._hotkey.start()

    def _bind_endpoint(self, force: bool = False) -> bool:
        """Point the mute control at the selected output; False when it is gone.

        `force` re-reads the endpoint list even when the name did not change, so
        a cable reinstalled under the same name is not served from a stale COM
        object.
        """
        name = self.playback_box.get().strip()
        if not name:
            return False
        if force or name != self._endpoint_name:
            if not self._endpoint.resolve(name):
                return False
            self._endpoint_name = name
        return self._endpoint.bound

    def _sync_mute_state(self) -> None:
        """Follow the mute state of the endpoint the window is pointing at."""
        if not windows_audio.AVAILABLE:
            return
        if not self._bind_endpoint(force=True):
            return
        state = self._endpoint.muted()
        if state is not None:
            self._muted = state
            self.mute_var.set(state)

    def _toggle_mute(self) -> None:
        wanted = bool(self.mute_var.get())
        if not windows_audio.AVAILABLE:
            self.mute_var.set(False)
            self._log("Mute is unavailable: pycaw is not installed.")
            return
        name = self.playback_box.get().strip()
        # Muting a physical output would silence every app on it, so the hotkey
        # is limited to the virtual cable this app is built around.
        if not any(pattern.casefold() in name.casefold() for pattern in core.CABLE_PATTERNS):
            self.mute_var.set(False)
            self._log("Mute works only on a virtual cable output - select CABLE Input.")
            return
        if not self._bind_endpoint():
            self.mute_var.set(False)
            self._log(f"Mute: output '{name}' is not available.")
            return
        if not self._endpoint.set_muted(wanted):
            self.mute_var.set(not wanted)
            self._log("Could not change the mute state of the cable output.")
            return
        self._muted = wanted
        self._mute_owned = wanted
        self._log("Microphone muted - the cable gets silence." if wanted
                  else "Microphone unmuted.")

    def _hide_to_tray(self) -> None:
        if self.tray is None:
            self._quit()
            return
        self.withdraw()
        if not self._tray_hint_shown:
            self._tray_hint_shown = True
            with suppress(Exception):
                self.tray.notify(
                    "micchain keeps running. Right-click the tray icon and pick Exit to quit.",
                    "micchain",
                )
            self._log("Hidden to the tray. Right-click the tray icon -> Exit to quit.")

    def _show_window(self) -> None:
        self.deiconify()
        with suppress(tk.TclError):
            self.state("normal")
        self.lift()
        self.attributes("-topmost", True)
        self.after(START_DELAY_MS, lambda: self.attributes("-topmost", False))
        self.focus_force()

    def _on_unmap(self, event: tk.Event) -> None:
        # Minimizing (not withdraw) sends the window to the tray as well.
        if event.widget is self and self.wm_state() == "iconic":
            self.after(0, self._hide_to_tray)

    def _quit(self) -> None:
        if self.engine is not None and self.engine.is_alive():
            self.engine.stop()
            self.engine.join(timeout=3.0)
        self.destroy()

    def _cancel_after(self, attr: str) -> None:
        after_id = getattr(self, attr, None)
        if after_id is not None:
            with suppress(Exception):
                self.after_cancel(after_id)
            setattr(self, attr, None)

    def destroy(self) -> None:
        # Cancel the event poll and stop the tray thread here as well: any teardown
        # path (tray Exit, exception, tests) must leave no live threads behind,
        # otherwise the process never exits.
        self._closing = True
        self._cancel_restart()
        if self._hotkey is not None:
            with suppress(Exception):
                self._hotkey.stop()
            self._hotkey = None
        # Do not leave the cable muted for every other app after micchain exits.
        if self._mute_owned and self._muted:
            self._endpoint.set_muted(False)
            self._muted = False
        self._cancel_after("_save_id")
        self._cancel_status_restore()
        # Any teardown path must stop the engine here: the thread owns the
        # plugins, chain and device, and leaving it alive leaks them.
        self._stop_monitor()
        engine = self.engine
        if engine is not None and engine.is_alive():
            engine.stop()
            engine.join(timeout=3.0)
        self.engine = None
        self._cancel_after("_after_id")
        if self.tray is not None:
            with suppress(Exception):
                self.tray.stop()
            self.tray = None
        if self._icons:
            with suppress(Exception):
                for handle in self._icons:
                    ctypes.windll.user32.DestroyIcon(ctypes.c_void_p(handle))
            self._icons = []
        super().destroy()

    # ------------------------------------------------------------ devices ---
    def _refresh_devices(self, keep_selection: bool = True) -> None:
        try:
            self._capture_devs, self._playback_devs = core.enum_devices()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("micchain", f"Could not enumerate devices:\n{exc}")
            return

        capture_names = [d["name"] for d in self._capture_devs]
        playback_names = [d["name"] for d in self._playback_devs]
        self.capture_box["values"] = capture_names
        self.playback_box["values"] = playback_names

        cable = core.detect_cable(self._playback_devs)
        if cable is None:
            self.cable_hint.configure(
                text="No virtual cable found - install VB-Cable and reboot.",
                foreground=BAD_FG,
            )
        else:
            self.cable_hint.configure(text=f"Cable found: {cable['name']}", foreground=OK_FG)

        want_capture = str(self.cfg.get("capture_device", ""))
        want_playback = str(self.cfg.get("playback_device", ""))

        # Resolve names for display only; self.cfg keeps "" for auto-detect.
        capture_sel = want_capture if keep_selection else ""
        playback_sel = want_playback if keep_selection else ""

        if core.find_device(self._capture_devs, capture_sel) is None:
            if want_capture:
                self._log(f"Input '{want_capture}' is gone - using the default microphone.")
            default_in = core.default_device(self._capture_devs)
            capture_sel = default_in["name"] if default_in else ""
        if core.find_device(self._playback_devs, playback_sel) is None:
            if want_playback:
                self._log(f"Output '{want_playback}' is gone - using the detected output.")
            default_out = cable or core.default_device(self._playback_devs)
            playback_sel = default_out["name"] if default_out else ""

        self.capture_box.set(capture_sel)
        self.playback_box.set(playback_sel)
        self.buffer_box.set(str(self.cfg.get("buffer_frames", 480)))
        self._sync_mute_state()

    # ------------------------------------------------------------ plugins ---
    def _plugin_label(self, entry: dict[str, Any]) -> str:
        path = Path(entry["path"])
        count = len(entry.get("params") or {})
        suffix = f"   -   parameters: {count}" if count else ""
        return f"{path.name}{suffix}"

    def _refresh_plugin_list(self) -> None:
        self.plugin_list.delete(0, "end")
        for entry in self.cfg.get("plugins", []):
            self.plugin_list.insert("end", self._plugin_label(entry))
        self._refresh_gain_state()
        self._refresh_bundled_menu()

    def _refresh_bundled_menu(self) -> None:
        """List the plugins in plugins/; the ones already in the chain are greyed."""
        menu = self.bundled_menu
        menu.delete(0, "end")
        in_chain = {Path(str(e.get("path", ""))).name.casefold()
                    for e in self.cfg.get("plugins", [])}

        available = core.bundled_plugins()
        if not available:
            menu.add_command(label="(plugins/ is empty)", state="disabled")
            return
        for path in available:
            taken = path.name.casefold() in in_chain
            label = f"{path.name}{'  (in chain)' if taken else ''}"
            menu.add_command(
                label=label,
                state="disabled" if taken else "normal",
                command=lambda p=path: self._add_plugin(p),
            )

    def _refresh_gain_state(self) -> None:
        """The Gain slider drives DeeGain, so it is only usable when it is in the chain."""
        index = core.gain_plugin_index(self.cfg)
        self.gain_scale.configure(state="normal" if index is not None else "disabled")
        self.gain_hint.configure(
            text="" if index is not None else "no DeeGain in the chain - gain disabled"
        )
        if index is None:
            return
        # Follow the plugin entry (Parameters... may have changed it).
        self._syncing_gain = True
        try:
            self.gain_var.set(core.gain_db(self.cfg["plugins"][index]))
        finally:
            self._syncing_gain = False
        self._on_gain(str(self.gain_var.get()))

    def _on_gain(self, raw: str) -> None:
        try:
            db = float(raw)
        except (TypeError, ValueError):
            return
        self.gain_label.configure(text=f"{db:+.1f} dB")
        if self._syncing_gain:
            return
        index = core.gain_plugin_index(self.cfg)
        if index is None:
            return
        core.set_gain_db(self.cfg["plugins"][index], db)
        engine = self.engine
        if engine is not None and engine.is_alive():
            engine.set_gain(db)
        self._save_soon()

    def _selected_plugin(self) -> int:
        selection = self.plugin_list.curselection()
        return int(selection[0]) if selection else -1

    def _add_plugin_file(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Select a VST3 plugin",
            filetypes=[("VST3", "*.vst3"), ("DLL", "*.dll"), ("All files", "*.*")],
        )
        if chosen:
            self._add_plugin(Path(chosen))

    def _add_plugin_dir(self) -> None:
        chosen = filedialog.askdirectory(title="Select a .vst3 plugin folder (bundle)")
        if chosen:
            self._add_plugin(Path(chosen))

    def _add_plugin(self, path: Path) -> None:
        if not path.exists():
            messagebox.showerror("micchain", f"Path does not exist:\n{path}")
            return
        stored = core.plugin_path_for_config(path)
        self.cfg.setdefault("plugins", []).append({"path": stored, "params": {}})
        self._refresh_plugin_list()
        self.plugin_list.selection_set("end")
        self._log(f"Plugin added: {path.name}")
        if stored.startswith("..") or Path(stored).is_absolute():
            self._log(f"Note: {path.name} is outside the project folder - "
                      "moving the folder alone will break this entry.")

        # Two noise suppressors in series only cost CPU and smear the voice, so
        # say it once instead of silently stacking them.
        others = [Path(str(e["path"])).name for e in self.cfg["plugins"][:-1]
                  if _is_noise_suppressor(str(e["path"]))]
        if _is_noise_suppressor(str(path)) and others:
            self._log(f"Note: {', '.join(others)} is already a noise suppressor - "
                      "use one, or remove the other.")
        self._schedule_restart("plugin added")

    def _remove_plugin(self) -> None:
        index = self._selected_plugin()
        if index < 0:
            return
        name = self.cfg["plugins"][index]["path"]
        if messagebox.askyesno("micchain", f"Remove from the chain?\n{name}"):
            del self.cfg["plugins"][index]
            self._refresh_plugin_list()
            self._schedule_restart("plugin removed")

    def _move_plugin(self, delta: int) -> None:
        index = self._selected_plugin()
        if index < 0:
            return
        target = index + delta
        plugins = self.cfg["plugins"]
        if not (0 <= target < len(plugins)):
            return
        plugins[index], plugins[target] = plugins[target], plugins[index]
        self._refresh_plugin_list()
        self.plugin_list.selection_set(target)
        self._schedule_restart("plugin order changed")

    def _edit_params(self) -> None:
        index = self._selected_plugin()
        if index < 0:
            return
        entry = self.cfg["plugins"][index]
        raw = Path(entry["path"])
        path = raw if raw.is_absolute() else core.ROOT / raw
        if not path.exists():
            messagebox.showerror("micchain", f"Plugin not found:\n{path}")
            return

        try:
            self.configure(cursor="watch")
            self.update_idletasks()
            plugin = minihost.Plugin(str(path), sample_rate=48000)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("micchain", f"Could not load the plugin:\n{exc}")
            return
        finally:
            self.configure(cursor="")

        params = entry.setdefault("params", {})
        window = tk.Toplevel(self)
        window.title(f"Parameters - {path.name}")
        window.transient(self)
        window.resizable(False, False)
        frame = ttk.Frame(window, padding=12)
        frame.pack(fill="both", expand=True)

        widgets: list[tuple[str, tk.Variable, int]] = []
        for i in range(plugin.num_params):
            info = plugin.get_param_info(i)
            name = info["name"]
            current = params.get(name)
            if current is not None:
                with suppress(Exception):
                    plugin.set_param(i, core.param_from_value(plugin, i, current))
            value = plugin.get_param(i)

            row = ttk.Frame(frame)
            row.pack(fill="x", pady=3)
            is_bool = bool(info.get("is_boolean")) or info.get("num_steps") in (1, 2)
            if is_bool:
                var = tk.BooleanVar(value=value > 0.5)
                ttk.Checkbutton(
                    row,
                    text=f"{name}   ({plugin.param_to_text(i, 1.0)} / {plugin.param_to_text(i, 0.0)})",
                    variable=var,
                ).pack(side="left")
            else:
                var = tk.DoubleVar(value=value)
                ttk.Label(row, text=name, width=40, anchor="w").pack(side="left")
                scale = ttk.Scale(row, from_=0.0, to=1.0, variable=var, length=260)
                scale.pack(side="left", padx=(6, 6))
                current_text = tk.StringVar(value=plugin.param_to_text(i, value))
                ttk.Label(row, width=10, textvariable=current_text).pack(side="left")
                scale.configure(
                    command=lambda v, i=i, s=current_text, p=plugin: s.set(
                        p.param_to_text(i, float(v))
                    )
                )
            widgets.append((name, var, i))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))

        def apply_and_close() -> None:
            for name, var, i in widgets:
                if isinstance(var, tk.BooleanVar):
                    value = 1.0 if var.get() else 0.0
                else:
                    value = float(var.get())
                params[name] = plugin.param_to_text(i, value)
            plugin.close()
            window.destroy()
            self._refresh_plugin_list()
            self._log(f"Parameters of {path.name}: "
                      + ", ".join(f"{k}={v}" for k, v in params.items()))
            # Parameters go through the running stream: no restart, no gap.
            engine = self.engine
            if engine is not None and engine.is_alive():
                applied = sum(1 for name, value in params.items()
                              if engine.set_param(index, name, value))
                if applied:
                    self._log(f"Applied live to slot {index + 1} ({applied} parameter(s)).")
                else:
                    self._schedule_restart("parameters changed")
            else:
                self._save(silent=True)

        def cancel() -> None:
            plugin.close()
            window.destroy()

        ttk.Button(buttons, text="Apply", command=apply_and_close).pack(side="right", padx=(6, 0))
        ttk.Button(buttons, text="Cancel", command=cancel).pack(side="right")
        window.protocol("WM_DELETE_WINDOW", cancel)
        self._center_over_parent(window)

    # ------------------------------------------------------------- engine ---
    def _collect_cfg(self) -> dict[str, Any]:
        capture = self.capture_box.get().strip()
        playback = self.playback_box.get().strip()
        if capture:
            self.cfg["capture_device"] = capture
        if playback:
            self.cfg["playback_device"] = playback
        try:
            self.cfg["buffer_frames"] = int(self.buffer_box.get() or 480)
        except ValueError:
            self.cfg["buffer_frames"] = 480
        self.cfg.setdefault("sample_rate", 48000)
        return dict(self.cfg)

    def _start(self, quiet: bool = False) -> None:
        if self.engine is not None and self.engine.is_alive():
            # Already streaming: keep the buttons truthful instead of returning
            # with whatever state the last event happened to leave behind.
            self._set_running_ui(True)
            return
        if not self.cfg.get("plugins"):
            if not quiet:
                messagebox.showwarning("micchain", "Add at least one plugin to the chain.")
            return

        cfg = self._collect_cfg()
        self._save(silent=True)
        self._log("Starting...")
        self.status.configure(text="Starting...", foreground=NORMAL_FG)
        self._set_running_ui(True)

        self.engine = Engine(cfg, self.events)
        self.engine.start()

    def _missing_plugins(self) -> list[str]:
        """Bundles named in the chain whose files are not in plugins/ yet.

        The bundles ship with the repository, so this normally only fires after a
        plugin folder was deleted or a config.json from another machine lists a
        plugin that is not here.
        """
        missing: list[str] = []
        for entry in self.cfg.get("plugins") or []:
            raw = str(entry.get("path", "")).strip()
            if not raw:
                continue
            path = Path(raw) if Path(raw).is_absolute() else (core.ROOT / raw)
            if not path.exists() and path.name not in missing:
                missing.append(path.name)
        return missing

    def _autostart(self) -> None:
        """Run on launch: this is an audio route, so silence until Start is a bug."""
        if self._closing:
            return
        if not self.cfg.get("plugins"):
            self._log("No plugins in the chain - add one to start the stream.")
            return
        missing = self._missing_plugins()
        if missing:
            self._log("Plugin files are missing: " + ", ".join(missing))
            self.status.configure(text="Plugins missing", foreground=BAD_FG)
            if messagebox.askyesno(
                APP_TITLE,
                "These plugins are not in the plugins/ folder yet:\n\n"
                + "\n".join(f"  {name}" for name in missing)
                + "\n\nUnpack the bundled copies from downloads/ now?\n"
                "(SHA256-checked, the stream starts when they are in place.)",
            ):
                self._download_plugins()
                self._restart_after_install = True   # start once they are installed
            return
        self._start(quiet=True)

    # ---- menu actions ----------------------------------------------------- #
    def _open_page(self, url: str) -> None:
        try:
            webbrowser.open(url)
        except Exception as exc:  # noqa: BLE001
            self._log(f"Could not open {url}: {exc}")

    def _install_cable(self) -> None:
        """Run the VB-Cable installer that ships in cable/, elevated.

        The driver needs administrator rights, so this is the one action that
        leaves the "nothing is installed system-wide" rule - once, with a UAC
        prompt, and it is the same installer the user would start by hand.
        """
        setup = core.cable_installer()
        if setup is None:
            self._log("cable/ has no VB-Cable installer - opening the download page.")
            self._open_page(core.CABLE_PAGE)
            return
        cable = core.detect_cable(self._playback_devs)
        if cable is not None and not messagebox.askyesno(
            APP_TITLE,
            "VB-Cable is already installed - the output list shows\n\n"
            f"  {cable['name']}\n\n"
            "Run the installer again anyway?",
        ):
            return
        if not run_elevated(setup):
            self._log("Could not start the VB-Cable installer - administrator "
                      "rights refused? Run cable\\VB-Cable\\VBCABLE_Setup_x64.exe "
                      "by hand.")
            return
        self._log(f"VB-Cable installer started ({setup.name}). Reboot afterwards.")
        messagebox.showinfo(
            APP_TITLE,
            "The VB-Cable installer is running.\n\n"
            "Finish it, then REBOOT: the CABLE Input / CABLE Output devices only "
            "appear after the reboot. Then press Refresh.",
        )

    def _toggle_monitor(self) -> None:
        enabled = bool(self.monitor_var.get())
        self.cfg["monitor"] = enabled
        self._save(silent=True)
        if enabled:
            self._start_monitor()
        else:
            self._stop_monitor()

    def _toggle_autostart(self) -> None:
        wanted = bool(self.autostart_var.get())
        if not set_autostart(wanted):
            self.autostart_var.set(not wanted)
            self._log("Could not change the Windows autostart entry.")
            return
        self._log("micchain will start with Windows." if wanted
                  else "micchain will no longer start with Windows.")

    def _start_monitor(self) -> None:
        if self.monitor is not None and self.monitor.is_alive():
            return
        try:
            devices = core.monitor_devices()
        except Exception as exc:  # noqa: BLE001 - never escape into the Tk callback
            self._log(f"Monitoring failed: {exc}")
            self.monitor_var.set(False)
            return
        if devices is None:
            self.monitor_var.set(False)
            self._log("Monitoring needs CABLE Output and a speaker device - none found.")
            return
        self.monitor = Monitor(
            self.events,
            float(self.cfg.get("sample_rate", 48000)),
            int(self.cfg.get("buffer_frames", 480)),
        )
        self.monitor.start()

    def _stop_monitor(self) -> None:
        monitor = self.monitor
        if monitor is not None and monitor.is_alive():
            monitor.stop()
            monitor.join(timeout=2.0)

    def _on_monitor_event(self, payload: str) -> None:
        if payload == "on":
            self._log("Monitoring: the result is playing on the speakers.")
        elif payload == "off":
            self._log("Monitoring stopped.")
        elif payload.startswith("error:"):
            self._log("Monitoring failed - " + payload[len("error:"):].strip())
            self.monitor_var.set(False)

    def _download_plugins(self) -> None:
        """Unpack the bundled plugins from downloads/ (shipped with the project).

        The archives travel with the folder, so this is a repair/update path: it
        only reaches the network when an archive is missing or corrupted.
        """
        if self._downloading:
            return
        self._downloading = True
        self._plugins_failed = False
        self._cancel_restart()
        self._log("Checking the three plugins...")

        # A loaded VST3 DLL is locked by Windows, so the stream has to stop
        # before an outdated bundle can be replaced. It is restarted afterwards.
        engine = self.engine
        self._restart_after_install = engine is not None and engine.is_alive()
        if self._restart_after_install:
            self._log("Stopping the stream to update the plugins...")
            engine.stop()
            engine.join(timeout=3.0)
            if engine.is_alive():
                self._downloading = False
                self._restart_after_install = False
                self._log("Could not stop the stream - close micchain and retry.")
                return
            self.engine = None
            self._set_running_ui(False)

        def work() -> None:
            try:
                core.install_bundled_plugins(
                    lambda line: self.events.put(("log", line, None))
                )
                self.events.put(("plugins_ready", "", None))
            except Exception as exc:  # noqa: BLE001
                self.events.put(("log", f"Plugin download failed: {exc}", None))
                self.events.put(("plugins_ready", "failed", None))
            finally:
                self.events.put(("plugins_done", "", None))

        threading.Thread(target=work, daemon=True, name="micchain-plugins").start()

    def _open_guide(self) -> None:
        window = tk.Toplevel(self)
        window.title("Plugin install guide")
        window.transient(self)
        window.geometry("720x560")

        frame = ttk.Frame(window, padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)

        text = tk.Text(frame, wrap="word", width=1, height=1)
        text.grid(row=0, column=0, sticky="nsew")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        scroll.grid(row=0, column=1, sticky="ns")
        text.configure(yscrollcommand=scroll.set)

        lines = [GUIDE_TEXT.strip(), "", "Bundled plugins:"]
        for source in core.PLUGIN_SOURCES:
            state = "installed" if core.plugin_present(source["bundle"]) else "MISSING"
            lines.append(f"  {source['name']:<8} {source['bundle']:<32} {state}")
            lines.append(f"           {source['note']}")
            lines.append(f"           {source['page']}")
        text.insert("1.0", "\n".join(lines))
        text.configure(state="disabled")

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Close", command=window.destroy).pack(side="right")
        ttk.Button(buttons, text="Download the 3 plugins",
                   command=self._download_plugins).pack(side="right", padx=(0, 6))
        ttk.Button(buttons, text="Install VB-Cable...",
                   command=self._install_cable).pack(side="right", padx=(0, 6))

        self._center_over_parent(window, vertical_divisor=4)

    def _stop(self) -> None:
        self._cancel_restart()
        self._restarting = False
        engine = self.engine
        if engine is None or not engine.is_alive():
            # Nothing is streaming: make that visible instead of leaving a dead
            # Stop button.
            self._set_running_ui(False)
            return
        self._log("Stopping...")
        self.status.configure(text="Stopping...", foreground=NORMAL_FG)
        self.stop_btn.configure(state="disabled")
        engine.stop()

    # ---- live apply ------------------------------------------------------- #
    # Parameters travel through the running stream (Engine.set_param), but the
    # chain structure is fixed when AudioDevice is opened: adding, removing or
    # reordering a plugin means closing and reopening the device. That is a
    # short gap in the audio, so changes are debounced - clicking Up three times
    # restarts once, not three times.
    def _on_route_changed(self) -> None:
        self._save(silent=True)
        self._sync_mute_state()
        self._schedule_restart("route changed")

    def _schedule_restart(self, reason: str) -> None:
        self._save(silent=True)
        self._cancel_after("_restart_id")
        self._restart_id = self.after(RESTART_DEBOUNCE_MS,
                                      lambda: self._restart_engine(reason))

    def _cancel_restart(self) -> None:
        self._cancel_after("_restart_id")

    def _restart_engine(self, reason: str = "") -> None:
        self._restart_id = None
        if self._closing:
            return
        engine = self.engine
        # Stopped by the user: the change is saved and the next Start uses it.
        # Only a stream that is already running gets reopened.
        if engine is None or not engine.is_alive():
            self._restarting = False
            return
        if not self._restarting:
            self._restarting = True
            self._log(f"Reopening the stream ({reason})...")
            self.status.configure(text="Reopening...", foreground=NORMAL_FG)

        engine.stop()
        engine.join(timeout=2.0)
        if engine.is_alive():
            # The device is taking its time. Starting a second engine now would
            # fight it for the device, and detaching the old one would leave the
            # buttons pointing at nothing - so wait and try again.
            self._restart_id = self.after(500, lambda: self._restart_engine(reason))
            return

        self._restarting = False
        self.engine = None
        self._start(quiet=True)

    def _save_soon(self) -> None:
        """Debounced silent save, so dragging the gain does not rewrite the file
        on every pixel."""
        self._cancel_after("_save_id")
        self._save_id = self.after(SAVE_DEBOUNCE_MS, self._save_soon_now)

    def _save_soon_now(self) -> None:
        self._save_id = None
        if not self._closing:
            self._save(silent=True)

    def _drain_events(self) -> None:
        if self._closing:
            return
        try:
            while True:
                kind, payload, uid = self.events.get_nowait()
                # Engine events carry the engine id. A replaced engine still
                # posts its final "stopped", and honouring that would leave the
                # window showing Start enabled / Stop disabled while the new
                # engine is happily running.
                if uid is not None and (self.engine is None or uid != self.engine.uid):
                    continue
                if kind == "log":
                    self._log(payload)
                elif kind == "running":
                    self.status.configure(text=payload, foreground=OK_FG)
                    self._log(payload)
                    self._set_running_ui(True)
                    self._set_tray_title("micchain - running")
                    if self.monitor_var.get():
                        self._start_monitor()
                elif kind == "error":
                    self.status.configure(text="Error: " + payload, foreground=BAD_FG)
                    self._log("ERROR: " + payload)
                    self._set_tray_title("micchain - error")
                elif kind == "stopped":
                    self.status.configure(text="Stopped", foreground=BAD_FG)
                    self._set_running_ui(False)
                    self._log("Stopped.")
                    self._set_tray_title("micchain - stopped")
                    self._stop_monitor()
                elif kind == "monitor":
                    self._on_monitor_event(payload)
                elif kind == "plugins_ready":
                    if payload != "failed":
                        for change in core.migrate_plugin_entries(self.cfg):
                            self._log(f"Config migrated: {change}")
                        self._save(silent=True)
                        self._log("Plugins ready - see 'Add bundled...'.")
                        self._refresh_plugin_list()
                    self._plugins_failed = payload == "failed"
                elif kind == "plugins_done":
                    self._downloading = False
                    if self._restart_after_install:
                        self._restart_after_install = False
                        if not self._plugins_failed:
                            self._log("Restarting the stream with the updated plugins...")
                            self._start(quiet=True)
                elif kind == "toggle_mute":
                    self.mute_var.set(not self.mute_var.get())
                    self._toggle_mute()
                elif kind == "show":
                    self._show_window()
                elif kind == "quit":
                    self._quit()
                    return  # window is gone - do not reschedule
        except queue.Empty:
            pass
        self._sync_buttons()
        if not self._closing:
            self._after_id = self.after(EVENT_POLL_MS, self._drain_events)

    def _sync_buttons(self) -> None:
        """Reconcile the buttons with the engine, whatever the event order was.

        Only obviously contradictory states are corrected, so a transient
        "Starting..." or "Reopening..." is not fought over every 100 ms."""
        if self._closing or self.engine is None:
            return
        alive = self.engine.is_alive()
        start_state = str(self.start_btn.cget("state"))
        stop_state = str(self.stop_btn.cget("state"))
        if alive and stop_state == "disabled" and start_state == "normal":
            self._set_running_ui(True)
            if self.status.cget("text") == "Stopped":
                self.status.configure(text="Running", foreground=OK_FG)
        elif not alive and start_state == "disabled" and stop_state == "normal":
            self._set_running_ui(False)

    def _set_running_ui(self, running: bool) -> None:
        """Buttons follow the stream, never the order in which events arrive."""
        self.start_btn.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")

    # -------------------------------------------------------------- misc ----
    def _log(self, text: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {text}\n")
        # The window lives for days: keep only the tail, the file has the rest.
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{lines - MAX_LOG_LINES + 1}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _save(self, silent: bool = False) -> None:
        cfg = self._collect_cfg()
        try:
            core.save_config(cfg)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("micchain", f"Could not save config.json:\n{exc}")
            return
        self._log(f"Settings saved to {core.CONFIG_PATH.name}.")
        if not silent:
            # "Settings saved" is a 1 s confirmation: the status line is the
            # only place that says whether the microphone is streaming, so it
            # must go back to that instead of staying on "Settings saved".
            current = (str(self.status.cget("text")), str(self.status.cget("foreground")))
            if current[0] != "Settings saved":
                self._status_before_save = current
            self._cancel_status_restore()
            self.status.configure(text="Settings saved", foreground=NORMAL_FG)
            self._status_id = self.after(STATUS_RESTORE_MS, self._restore_status)

    def _restore_status(self) -> None:
        self._status_id = None
        if self._status_before_save is None:
            return
        # An engine event (Running/Stopped/Error) may have replaced the message
        # during that second; that text is newer and must win.
        if str(self.status.cget("text")) != "Settings saved":
            return
        text, foreground = self._status_before_save
        self.status.configure(text=text, foreground=foreground)

    def _cancel_status_restore(self) -> None:
        self._cancel_after("_status_id")

    def _on_close(self) -> None:
        # Closing the window does not quit: the app keeps running in the tray and
        # full exit is only possible from the tray menu (Exit).
        self._hide_to_tray()


def main() -> int:
    # Must run before the first window is created so the taskbar uses our icon
    # and does not group the app under the Python interpreter.
    with suppress(Exception):
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    enable_dpi_awareness()
    core.setup_logging()

    if not acquire_single_instance():
        root = tk.Tk()
        root.withdraw()
        messagebox.showinfo(
            "micchain",
            "micchain is already running.\nUse the tray icon (Show / Exit).",
        )
        root.destroy()
        return 0

    app = App()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
