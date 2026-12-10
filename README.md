# micchain

Microphone -> VST3 chain (RNNoise and any other effects) -> virtual audio cable.
OBS / Discord / Zoom then see the result as a normal microphone: **CABLE Output**.

Everything lives in this folder: the `.venv` environment, plugins in `plugins/`,
their release archives in `downloads/`, the VB-Cable installer in `cable/`,
settings in `config.json` + `config.local.json`, log in `logs/micchain.log`,
offline pip wheels in `wheels/`, app icon in `assets/`.
Nothing is installed system-wide except the cable driver itself (once, with a
UAC prompt - Windows has no other way to load a virtual audio device).
Runtime dependencies: `minihost`, `pystray`, `pillow`, `pycaw`
(see `requirements.txt`).

The VST3 binaries, the plugin archives, the VB-Cable driver pack and the pip
wheels are **committed to the repository**, so a clone runs without downloading
anything. The app can still fetch or repair them itself (SHA256-checked) from
**Preferences -> Download the 3 plugins** when an archive is missing.

The routing mirrors [MicVST](https://github.com/philipz794/MicVST) (C++/JUCE):
default system microphone on the input, priority search for a virtual cable on
the output, 48 kHz, 10 ms buffer, plugins in series.

```
microphone -> micchain (VST3 chain) -> CABLE Input -> [VB-Cable] -> CABLE Output -> OBS/Discord
```

## Install

```
git clone https://github.com/stackchief-re/miccchain.git
cd micchain
setup.bat
run.bat
```

Windows only. A system Python 3.10+ is needed once to create `.venv`;
everything else stays inside the folder. `setup.bat` installs the dependencies
from `wheels/` when they cover the local Python (no network needed) and falls
back to PyPI otherwise. The plugins and the VB-Cable installer are already in
the clone.

## Quick start

1. **VB-Cable** must be installed - one-time, as administrator, then reboot.
   The official installer ships in `cable/`: **Preferences -> Install VB-Cable...**
   (or run `cable\VB-Cable\VBCABLE_Setup_x64.exe` by hand as administrator).
2. `setup.bat` - once: creates `.venv` and installs the pinned requirements
   (`minihost`, `pystray`, `pillow`, `pycaw`) from `wheels/`. It refuses
   Python older than 3.10.
3. `run.bat` - opens the window. The chain is complete from the first start (the
   three plugins are in the clone), so the stream **starts by itself** - there is
   no Start press. Pick input/output only if the defaults are wrong.
4. In OBS/Discord select the microphone **`CABLE Output (VB-Audio Virtual Cable)`**.

## Window (tkinter)

The menu bar holds the one-off settings, so the window itself stays about the
audio chain:

| Preferences | |
|---|---|
| **Monitor microphone (hear the result)** | plays what goes into the cable on your speakers - a second, independent stream tapping `CABLE Output`. Stops and restarts with the main stream, and the choice is saved as `monitor` in `config.local.json`. |
| **Mute microphone (Ctrl+Alt+M)** | mutes the cable endpoint (`CABLE Input`) without touching the stream, so OBS/Discord get silence instantly. Works from the window menu, the tray and the global hotkey. |
| **Start with Windows (autostart)** | adds or removes one value, `micchain`, under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. At logon Windows runs `.venv\Scripts\pythonw.exe -X utf8 gui.py` - the same three things `run.bat` does (UTF-8, project folder, `pythonw`), so no console window flashes. Needs no administrator rights, and **Task Manager > Startup apps** lists it too. The choice lives in the registry, not in `config.json`. |
| **RNNoise / DeeGain / elNoise page** | opens the plugin's home page in the browser |
| **Download the 3 plugins** | unpacks the three bundles into `plugins/` and **updates an outdated bundle** (the installed binary is compared with the archive), using the shipped `downloads/*.zip` and downloading only what is missing. The archives are checked against their SHA256. The stream is stopped and restarted when a bundle must be replaced. Runs in the background, the log shows progress. The bundles are already in the repository, so this is a repair/update path. |
| **Install VB-Cable...** | starts the official driver setup that ships in `cable/VB-Cable/` with a UAC prompt (administrator rights are required to load a driver), then asks for the reboot that makes `CABLE Input`/`CABLE Output` appear. If the folder is empty it falls back to the VB-Cable page. |
| **VB-Cable page** | opens https://vb-audio.com/Cable/ - origin, donationware note and updates. |
| **Plugin install guide...** | a window with the cable setup, the three plugins, troubleshooting and the "voice heard twice" fix |
| **Exit** | quits the app (same as the tray menu) |

* **Input (microphone)** - capture device list; defaults to the system microphone.
* **Output (cable)** - playback device list; defaults to the first cable found:
  `CABLE Input` -> `VB-Audio` -> `VoiceMeeter Input` -> `Virtual Audio Cable`.
  A red hint appears under the list when no cable is installed.
* **Buffer** - 480 = 10 ms at 48 kHz (MicVST default). 240 = lower latency,
  960/1920 = more stable on a weak CPU.
* **Gain** - trim from **-20 to +20 dB**, applied by `DeeGain.vst3` (zero
  latency). Moving it while the stream runs takes effect immediately (no
  restart, no clicks) and the value is saved with the plugin's parameters. The
  slider is greyed out when DeeGain is not in the chain.
* **Plugin chain** - `Add bundled...` (a menu of the plugins already in
  `plugins/`, so nothing has to be hunted down in a file dialog),
  `Add file...` / `Add folder...` (a VST3 bundle is a folder) in the toolbar
  under the list, `Up` / `Down` for order, `Remove`.
  **Double-click** a row (or `Parameters...`) to edit plugin parameters (for
  RNNoise: `VAD Threshold`, `VAD Grace Period`, `Mix`, `Bypass`; for elNoise:
  `Method`, `Suppression Level`, `VAD Threshold`, `Mono`, `Bypass`).
* **Start / Stop** - the stream **starts by itself** when the window opens, so
  there is nothing to press; Stop exists for a manual break. While stopped,
  edits are only saved (they are picked up by the next Start) - Stop stays
  stopped. The two buttons always mirror the real stream: Start is greyed while
  audio runs, Stop is greyed while it does not, even if events arrive late.
* **Save settings** - writes both config files. Every change saves them too, so the
  file is always current. The status line confirms with `Settings saved` for
  one second, then returns to the real `Running` / `Stopped` / `Error` text.
* **Log** - same lines as `logs/micchain.log`, plus the real parameters of the
  opened device (sample rate, buffer, channel count).

### Monitoring

`Preferences -> Monitor microphone` taps `CABLE Output` and plays it on the
default speakers, so you hear exactly what OBS/Discord get. It is a separate
device with its own zero-latency pass-through (`DeeGain` at 0 dB, because
`minihost` refuses an empty chain), so it never fights the main stream. Expect a
little extra delay: you hear the cable, which is already buffered.

## Live updates

Nothing needs a restart, but the two kinds of change are applied differently:

| change | how it is applied |
|---|---|
| Gain slider, `Parameters...` | **in the running stream** (`send_param`), no gap, no clicks |
| `Up` / `Down`, add, remove a plugin | the stream is **reopened** (~0.2 s of silence) |
| input/output device, buffer | the stream is **reopened** (~0.2 s of silence) |

`minihost` fixes the plugin chain when the audio device is opened, so the
structure cannot change under a running stream: it is closed and reopened. That
is why such edits are debounced by 250 ms - pressing `Up` three times in a row
reopens once, not three times. The log says what happened
(`Reopening the stream (plugin order changed)...`).

The gain slider writes the file at most every 400 ms while you drag it.

## Tray and window behaviour

* **Resizable layout** - the window sizes itself from the actual content
  (`Layout: requested WxH, window WxH` is logged at startup) and cannot be
  shrunk below its content, so nothing is clipped. Stretching the window widens
  the device lists, plugin list and log; the action buttons stay in place
  (Start/Stop left, Save settings right).
* The process is declared **DPI aware** before the window is created, so on
  125/150% scaling the layout is computed in real pixels instead of the window
  being scaled like a bitmap.
* The taskbar/title-bar icon is `assets/micchain.ico`. The window receives
  Win32 icons sized for the current DPI (16/24/32/48 px, not one rescaled
  bitmap), and the **tray icon uses the very same frame**: `pystray` normally
  serialises the image and loads it with `LR_DEFAULTSIZE`, which always yields a
  32 px HICON and upscales a 16 px frame on the way, so the tray used to look
  softer than the taskbar button. `TrayIcon` loads the frame the notification
  area actually draws instead. Regenerate the icon with
  `.venv\Scripts\python.exe tools\make_icon.py` - it draws every size
  separately (16, 20, 24, 32, 40, 48, 64, 128, 256) instead of shrinking one
  large image.
* **Minimizing** or **closing** the window hides it to the tray - the audio stream
  keeps running and the window disappears from the taskbar.
* The tray icon shows the state in its tooltip: `micchain - running` /
  `micchain - stopped` / `micchain - error`.
* Tray menu: **Show micchain** (also a left double-click) restores the window,
  **Mute microphone** toggles the cable endpoint (checked while muted), **Exit**
  quits the app completely. There is no other way to quit - closing the window
  only hides it.
* A second copy does not start: it shows a hint and exits (single-instance mutex).
* Without `pystray`/`pillow` the tray is unavailable and closing the window quits
  instead (the log says so). Without `pycaw` mute is disabled, everything else
  keeps working.

## Autostart

**Preferences -> Start with Windows** writes one value, `micchain`, under
`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`:

```
".venv\Scripts\pythonw.exe" -X utf8 "gui.py"
```

That is what `run.bat` does - set the UTF-8 environment, use the project folder
and start `pythonw` instead of `python` - only without the console window a
`.bat` would flash at logon. `run.bat` stays the manual launcher; the logon
entry does not go through it. `gui.py` finds its own folder from `__file__`, so
the entry needs no working directory.

The entry lives in `HKCU`, so no administrator rights are needed, and Windows
also lists it under **Task Manager > Startup apps**. When the project folder is
moved, the next manual start rewrites the entry to the new path (the log says
`Autostart entry updated to this folder.`). It is never created automatically:
autostart is opt-in.

If a shortcut to `run.bat` was added to `shell:startup` by hand, remove it -
otherwise both start at logon and the second one only shows the "already
running" hint.

## config.json and config.local.json

The settings are split by what they describe:

* **`config.json`** - the chain: plugin paths and their parameters. Portable:
  copy it together with `plugins/` and the same chain starts on another PC.
* **`config.local.json`** - the machine: `sample_rate`, `buffer_frames`,
  `capture_device`, `playback_device`, `monitor`. Created with defaults on the
  first start; leave it behind when the folder is copied. It is **not** in the
  repository (it holds this machine's device names) - `config.local.example.json`
  shows the format.

```json
{
  "plugins": [
    {
      "path": "plugins/rnnoise.vst3",
      "params": {
        "VAD Threshold": "0.60",
        "VAD Grace Period (10ms per unit)": "20"
      }
    },
    {
      "path": "plugins/DeeGain.vst3",
      "params": {
        "Enable": "On",
        "Bypass": "Off",
        "Gain": "0.5000"
      }
    }
  ]
}
```

```json
{
  "sample_rate": 48000,
  "buffer_frames": 480,
  "capture_device": "Microphone (USB Audio Device)",
  "playback_device": "CABLE Input (VB-Audio Virtual Cable)",
  "monitor": false
}
```

* `Gain` in the DeeGain entry - trim as DeeGain's own normalized parameter:
  `0.0` = -20 dB, `0.5` = 0 dB, `1.0` = +20 dB. The window's **Gain** slider
  shows the same value in decibels and writes this number, so the slider and the
  **Parameters...** dialog never disagree. Older configs that kept a top-level
  `gain_db` are converted automatically on load.

* `monitor` - `true` when **Preferences -> Monitor microphone** is on, so the
  setting survives a restart (`config.local.json`).
* `capture_device` / `playback_device` - full device name or part of it
  (case-insensitive). Empty string means auto-detect (default microphone /
  first virtual cable). The window writes the currently selected names whenever
  you press **Save settings** or **Start**, so the choice survives a restart.
  Device names come from Windows and keep the system language, so on a
  non-English Windows the saved names are in that language - that is data,
  not UI text.
* `path` - **always relative to the project folder**. An absolute path from an
  older config is rewritten on load, so the chain survives a different drive
  letter or folder name. A plugin outside the folder is stored as
  `../../x.vst3`; the log warns that moving the folder alone will break it.
* `params` - human-readable values as the plugin shows them (a plain number
  works too: `"VAD Threshold": 0.7`).
* An elNoise entry takes `"Method": "RNNoise"` (or `"RNNoise Lite"` / `"Speex"`),
  `"Mono": "On"`, `"VAD Threshold"`, `"VAD Grace Period"`.
* Both files are written atomically (temp file + replace). A broken file is
  moved to `<name>.broken` and the app starts with the defaults instead of
  refusing to run.
* An older single `config.json` that still holds the machine keys is split
  automatically on the first start: they move to `config.local.json` and the
  portable file keeps only the chain.

## Portable use

The folder is self-contained: `.venv`, `plugins/`, `downloads/`, `cable/`,
`wheels/`, the configs, `logs/`, the icon - no path outside the folder is used
(the autostart entry and the installed cable driver are the two exceptions, see
below).

To move it to another PC or a USB drive:

1. Copy the whole folder, or just `git clone` it: the plugins, the archives, the
   VB-Cable installer and the pip wheels are part of the repository.
2. Delete `.venv` (it contains absolute paths) and `config.local.json` (device
   names of the old machine) from the copy.
3. Run `setup.bat` once: it checks for Python 3.10+ and installs the pinned
   versions from `requirements.txt` out of `wheels/` - no network needed.
4. Run `run.bat`. `config.local.json` is created with defaults and the devices
   are auto-detected; pick them if the defaults are wrong.

`plugins/`, `downloads/` and `cable/` are plain files, so the chain, the
archives and the installer travel with the folder - or the app recreates the
bundles from **Download the 3 plugins**. Plugin paths in `config.json` are
relative, so they survive a different drive letter or folder name; only a plugin
that lives outside the folder is stored as `../../...` and needs the same
neighbour layout.

`tools/check_bundles.py` re-checks everything that ships inside the folder
(SHA256 of the archives and the cable pack, the installed bundles, the wheels):

```
.venv\Scripts\python.exe tools\check_bundles.py
```

Autostart is the only thing stored outside the folder (`HKCU\...\Run`). It
holds an absolute path, so after moving the folder it is rewritten on the next
manual start - at logon the old path would simply fail. If the folder is on a
removable drive that is not always plugged in, turn autostart off.

## Noise suppression

Two noise-suppression plugins ship in `plugins/`;
use **one at a time** - they do the same job, so stacking them only costs CPU
and smears the voice.

| | RNNoise | elNoise |
|---|---|---|
| file | `rnnoise.vst3` (v1.22) | `elNoise.vst3` (v1.2.0) |
| engines | RNNoise | Speex, RNNoise, RNNoise Lite (`Method`) |
| latency | **1440 samples (30 ms)**, reported by the plugin | **480 samples (10 ms)** |
| channels | stereo (2 in / 2 out) | **mono by default** (`Mono = On`, ~half the CPU), stereo optional |
| parameters | `VAD Threshold`, `VAD Grace Period`, `Retroactive VAD Grace Period`, `Mix`, `Bypass` | `Method`, `Suppression Level` (-60…0 dB), `VAD Threshold`, `VAD Grace Period`, `Mono`, `Eco Mode`, `Bypass` |
| character | neural, strong on steady noise, can dull the voice | same RNNoise models plus the classic SpeexDSP (the OBS filter); mono keeps the CPU low |

RNNoise is active in `config.json` by default. elNoise is **installed but not in
the chain**, so it does not appear in the plugin list until you add it: press
**Add bundled...** and pick `elNoise.vst3` (the menu lists everything in
`plugins/` and greys out what is already there).

To actually switch:

1. **Add bundled...** -> `elNoise.vst3`.
2. Select the RNNoise row and press **Remove** (or open its **Parameters...**
   and tick `Bypass` - but the latency stays, see below).
3. In **Parameters...** pick `Method`: `RNNoise` (best quality), `RNNoise Lite`
   (lighter) or `Speex` (very cheap). `Suppression Level` (-30 dB default) only
   affects Speex; `VAD Threshold` / `VAD Grace Period` drive the RNNoise gate.

elNoise reports 10 ms for every engine, even while bypassed, so a bypassed
elNoise still adds 10 ms to the chain. RNNoise v1.22 reports its real 30 ms
(`chain latency 1440 samples` in the log); v1.10 reported 0, which is why older
notes called it latency-free. That is why elNoise is not in the default chain:
leave it out unless you actually use it.

## Gain

`DeeGain.vst3` (DOTEC-AUDIO, free) is the trim in the chain: **0 samples of
latency**, -20…+20 dB, nothing else touched. It sits last by default, so it sets
the level OBS/Discord receive.

* The **Gain** slider in the window is the same control. It converts dB to the
  plugin parameter and pushes the change into the running stream
  (`send_param`), so the level can be ridden live without restarting.
* DeeGain exposes one normalized 0…1 parameter that is linear in dB
  (0.0 = -20 dB, 0.5 = 0 dB, 1.0 = +20 dB) and has no dB text of its own.
  micchain does the conversion; the value is stored in the DeeGain entry's
  `params` like every other plugin parameter, so **Parameters...** and the
  slider stay in sync.
* Removing DeeGain from the chain greys the slider out; the other plugins keep
  their own levels.
* There is **no limiter**: +20 dB on a loud microphone will clip. Watch the
  level in OBS/Discord while setting it.

## Plugins

All three bundles ship in `plugins/`, their untouched release archives in
`downloads/` (SHA256 pinned in `main.py`, re-checked by
`tools/check_bundles.py`).

RNNoise from [werman/noise-suppression-for-voice v1.22](https://github.com/werman/noise-suppression-for-voice/releases)
(`plugins/rnnoise.vst3`; the release archive is kept in `downloads/`).
The plugin requires **48 kHz**, which is exactly what micchain uses.

elNoise: [elNoise 1.2.0](https://github.com/elem3n7ary/elnoise/releases)
(`plugins/elNoise.vst3`, archive + `SHA256SUMS.txt` in `downloads/`).
GPL-3.0-or-later, built on RNNoise, [SpeexDSP](https://github.com/xiph/speexdsp)
(BSD-3-Clause) and the VST3 SDK. It replaced the old
`SpeexNoiseSuppression.vst3` (same plugin ID): the installer renames the old
bundle to `.disabled` and moves a config entry to `elNoise.vst3`
(`Method = Speex`). The DLL is not code-signed, so SmartScreen may warn.

Gain: [DeeGain 1.2.1](https://dotec-audio.com/deegain.html) by DOTEC-AUDIO
(`plugins/DeeGain.vst3`, archive in `downloads/`). Freeware, no account and no
activation; the zip also contains VST2 and AAX builds, only the VST3 is used.

Add more VST3 plugins with `Add folder...` (bundle layout) or `Add file...`
(single-file `.vst3`). Order in the list is processing order.

## If there is no sound

Check in this order:

1. **Windows Settings > Privacy & security > Microphone** - desktop apps must be
   allowed to access it.
2. **Classic Sound panel > Recording** - the microphone level must not be 0 and
   the device must not be muted; the level bar should move when you speak.
   (The Windows level is the reliable indicator: a script reading the same
   capture device can legitimately see exact zeros while the device is fine.)
3. The status line and the log should show
   `Running: ... 48000 Hz, buffer 480 (10.0 ms), 2 channels` right after the
   window opens (the stream starts by itself).
4. In OBS/Discord the selected microphone must be `CABLE Output`, not the mic.
5. If the microphone does not support 48 kHz (or is fixed at 44.1), RNNoise
   behaves badly: **Sound > Recording > Properties > Advanced > 48000 Hz**.

## If your voice is heard twice while screen sharing

The cable is a *playback* device, so Discord's "share computer audio" can capture
it in addition to your microphone - the same voice arrives twice:

```
microphone -> micchain -> CABLE Input -> CABLE Output -> Discord (microphone)
                               `-> Discord screen-share audio capture
```

Fix it on the Discord side, not in micchain: turn **Share audio** off for the
stream, or share the sound of one application instead of "all apps". Muting
`CABLE Input` (including the mute hotkey) only silences the whole path - it does
not remove the duplicate.

## Limitations

* **Mute only on a virtual cable.** The hotkey mutes the cable endpoint; muting
  a physical output would silence every app on it, so the menu refuses that.
* **The bundled RNNoise VST3 is stereo** (2 in / 2 out), so a chain built on it
  runs stereo. elNoise offers a real mono mode (`Mono = On`) if CPU matters.
* **Autostart is a registry value, not a Startup shortcut.** If a `run.bat`
  shortcut is still in `shell:startup`, delete it: both would start at logon and
  the second copy only shows the "already running" hint.
* **No command line.** The window is the only entry point; the engine module
  (`main.py`) has no CLI of its own.
* `minihost` selects devices **by index** (not by name), so names from the config
  are resolved to indices on every start - after changing hardware just press
  **Refresh**.

## Layout

```
micchain/
  main.py            engine: config, logging, devices, plugin chain
  gui.py             tkinter window, tray icon, plugin chain editor
  win32_ui.py        Win32 shell helpers: per-DPI icons, single instance
  windows_audio.py   endpoint mute (pycaw)
  hotkey.py          global Ctrl+Alt+M listener (Win32 RegisterHotKey)
  run.bat            start the window (pythonw, no console)
  setup.bat          create .venv + install requirements
  requirements.txt   pinned dependency versions (setup.bat)
  config.json        portable settings: the plugin chain
  config.local.json  machine settings: devices, buffer, monitor (git-ignored)
  config.local.example.json  the same keys with defaults
  assets/            micchain.ico (+ .png preview)
  tests/             unittest suite for the pure engine helpers
  tools/make_icon.py regenerates the icon (one drawing per size)
  tools/check_bundles.py  verifies the shipped archives, bundles and wheels
  plugins/           VST3 plugins (rnnoise, elNoise, DeeGain) - committed
  downloads/         their release archives, SHA256-pinned - committed
  cable/             official VB-Cable driver pack + installer - committed
  wheels/            offline pip wheels for Python 3.10-3.14 - committed
  logs/              micchain.log (+ rotated backups) - git-ignored
  .venv/             local Python environment - git-ignored
  LICENSE            MIT
```

## Tests

```
.venv\Scripts\python.exe -m unittest discover -s tests
```

Unit tests for the pure helpers in `main.py`: config loading and migration,
gain conversion, device matching, parameter parsing. They need no audio device
and never touch the real config files (the paths are patched to a temp folder).

## Licenses

`micchain` itself is **MIT** (see `LICENSE`). It is a small wrapper around
`minihost` (MIT) and plugins under their own licenses. The RNNoise plugin is
GPL-3.0 (werman/noise-suppression-for-voice). elNoise is GPL-3.0-or-later and
uses RNNoise, SpeexDSP (BSD-3-Clause) and the VST3 SDK (MIT).
DeeGain is freeware by DOTEC-AUDIO (see the EULA in its zip).
VB-Cable is a free driver by VB-Audio.
The routing idea comes from MicVST (GPL-3.0); the code here is independent Python.

The GPL bundles are redistributed here as released, together with their
archives, which is what the GPL allows. **The other two are different:**

* `cable/` carries the unmodified VB-Cable pack, which its licence permits as
  is (no modification, no integration into another installer) provided the
  origin (www.vb-cable.com) and its donationware model are mentioned - see
  `cable/README.md`. Repackaging the driver into an installer of our own would
  need VB-Audio's permission.
* `downloads/DeeGain-1.2.1-win64.zip` is DOTEC-AUDIO freeware; its EULA is the
  one to read before publishing this folder. If that is a problem, delete
  `downloads/DeeGain-1.2.1-win64.zip` + `plugins/DeeGain.vst3`, keep the folder
  private, or fetch DeeGain through the app (`Preferences -> Download the 3
  plugins`) on the target machine instead.
