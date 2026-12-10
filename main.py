"""micchain - route a microphone through a VST3 chain into a virtual audio cable.

Engine module: config, logging, device resolution, plugin chain. The window
(gui.py) is the only entry point; plugins, the VB-Cable installer, config and
logs all live in the project folder. Only the cable driver itself is installed
system-wide - once, with a UAC prompt, because Windows has no other way to load
a virtual audio device.

Routing follows the MicVST approach (https://github.com/philipz794/MicVST):
  * input  - the default system microphone (or one picked in the UI);
  * output - the first virtual cable found, CABLE Input taking priority;
  * 48 kHz, device-native buffer (480 samples = 10 ms);
  * plugins run in series, their parameters are addressed by name.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import shutil
from contextlib import ExitStack
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Callable, Sequence

import minihost

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"            # portable: plugin chain only
LOCAL_CONFIG_PATH = ROOT / "config.local.json"  # machine: devices, buffer, monitor
LOG_DIR = ROOT / "logs"
LOG_PATH = LOG_DIR / "micchain.log"

log = logging.getLogger("micchain")

# Order matters: same as MicVST - VB-Cable first, then other virtual cables.
CABLE_PATTERNS = (
    "CABLE Input",         # VB-Audio Virtual Cable (recommended)
    "VB-Audio",            # Hi-Fi Cable and other VB-Audio cables
    "VoiceMeeter Input",   # VoiceMeeter VAIO / Aux
    "Virtual Audio Cable", # VAC ("Line 1 (Virtual Audio Cable)")
)

# The recommended cable ships with the project: the official, unmodified VB-Cable
# driver pack is unpacked in cable/VB-Cable/, so a fresh clone installs it without
# a download. CABLE_PAGE stays as the fallback and the documentation link.
CABLE_PAGE = "https://vb-audio.com/Cable/"
CABLE_DIR = ROOT / "cable" / "VB-Cable"
CABLE_SETUP_X64 = CABLE_DIR / "VBCABLE_Setup_x64.exe"
CABLE_SETUP_X86 = CABLE_DIR / "VBCABLE_Setup.exe"

# The Speex plugin was replaced by elNoise 1.2.0, which bundles Speex, RNNoise
# and RNNoise Lite in one VST3. The old bundle shares the plugin ID with the new
# one, so the installer disables it and configs are migrated.
LEGACY_SPEEX_BUNDLE = "SpeexNoiseSuppression.vst3"
ELNOISE_BUNDLE = "elNoise.vst3"

DEFAULT_CONFIG: dict[str, Any] = {
    "sample_rate": 48000,
    "buffer_frames": 480,   # 480 samples = 10 ms at 48 kHz (MicVST default); 0 = let the device decide
    "capture_device": "",    # empty = default microphone
    "playback_device": "",   # empty = first virtual cable found
    "monitor": False,
    "plugins": [
        {"path": "plugins/rnnoise.vst3", "params": {}},
        {"path": "plugins/DeeGain.vst3", "params": {}},
    ],
}

# Settings that describe the machine, not the chain. They are kept in
# config.local.json, so config.json can be copied to another PC as is: the
# device names, their buffer and the monitor flag are resolved there again.
LOCAL_KEYS: tuple[str, ...] = (
    "sample_rate",
    "buffer_frames",
    "capture_device",
    "playback_device",
    "monitor",
)


# --------------------------------------------------------------------------- #
# Gain
# --------------------------------------------------------------------------- #
# DeeGain (DOTEC-AUDIO) is a zero-latency trim. It exposes one normalized 0..1
# parameter that is linear in decibels from -20 to +20 (0.5 = 0 dB) and has no
# dB text of its own, so the conversion lives here. The value is stored in the
# plugin entry's "params" like every other parameter - one source of truth, so
# the Gain slider and the Parameters dialog cannot fight over it.
GAIN_PLUGIN_STEM = "deegain"
GAIN_PARAM = "Gain"
GAIN_MIN_DB = -20.0
GAIN_MAX_DB = 20.0


def is_gain_plugin(path: Path) -> bool:
    return path.name.casefold() == f"{GAIN_PLUGIN_STEM}.vst3"


def db_to_param(db: float) -> float:
    span = GAIN_MAX_DB - GAIN_MIN_DB
    return min(1.0, max(0.0, (db - GAIN_MIN_DB) / span))


def param_to_db(value: float) -> float:
    return GAIN_MIN_DB + value * (GAIN_MAX_DB - GAIN_MIN_DB)


def gain_plugin_index(cfg: dict[str, Any]) -> int | None:
    """Slot of the gain plugin in the chain, or None when it is not there."""
    for index, entry in enumerate(cfg.get("plugins") or []):
        if is_gain_plugin(Path(str(entry.get("path", "")))):
            return index
    return None


def gain_db(entry: dict[str, Any]) -> float:
    """Trim of a gain plugin entry in dB (0.0 when the parameter is unset)."""
    raw = (entry.get("params") or {}).get(GAIN_PARAM)
    if raw is None:
        return 0.0
    try:
        return param_to_db(float(raw))
    except (TypeError, ValueError):
        return 0.0


def set_gain_db(entry: dict[str, Any], db: float) -> None:
    entry.setdefault("params", {})[GAIN_PARAM] = f"{db_to_param(db):.4f}"


def param_from_value(plugin: Any, index: int, value: Any) -> float:
    """Convert a config value to a normalized parameter value.

    Some plugins (RNNoise, elNoise, DeeGain) return 0.0 from param_from_text()
    for both "On" and "Off", so a boolean saved by the Parameters dialog would
    silently come back as Off after a restart. Handle the words explicitly.
    """
    text = str(value).strip()
    try:
        info = plugin.get_param_info(index)
    except Exception:  # noqa: BLE001 - older minihost without the field
        info = {}
    if info.get("is_boolean") or info.get("num_steps") in (1, 2):
        lowered = text.casefold()
        if lowered in ("on", "true", "yes", "1"):
            return 1.0
        if lowered in ("off", "false", "no", "0"):
            return 0.0
    return float(plugin.param_from_text(index, text))


def apply_param(plugin: Any, name: str, value: Any) -> None:
    """Set one parameter from a config value (text, number or bool word).

    Text the plugin cannot parse falls back to a plain number; a value that
    fails both ways raises, so the caller can log it and carry on.
    """
    try:
        index = plugin.find_param(name)
        plugin.set_param(index, param_from_value(plugin, index, value))
    except Exception:  # noqa: BLE001 - text failed, try a plain number
        plugin.set_param_by_name(name, float(value))


def migrate_plugin_entries(cfg: dict[str, Any]) -> list[str]:
    """Point an old Speex entry at elNoise once the new bundle is installed.

    The two bundles share the plugin ID, so keeping the old path after the
    installer disabled it would make the engine fail with "plugin not found".
    The engine is kept unchanged: the entry just names a different file.
    """
    changes: list[str] = []
    for entry in cfg.get("plugins") or []:
        raw = str(entry.get("path", "")).strip()
        if Path(raw).name.casefold() != LEGACY_SPEEX_BUNDLE.casefold():
            continue
        new_path = Path(raw).with_name(ELNOISE_BUNDLE)
        target = new_path if new_path.is_absolute() else (ROOT / new_path)
        if not target.exists():
            continue
        entry["path"] = str(new_path) if new_path.is_absolute() else new_path.as_posix()
        params = entry.setdefault("params", {})
        params.setdefault("Method", "Speex")
        changes.append(f"plugin {raw} -> {entry['path']} (Method=Speex)")
    return changes


# --------------------------------------------------------------------------- #
# Config and logging
# --------------------------------------------------------------------------- #
def setup_logging(level: int = logging.INFO) -> None:
    """Log to logs/micchain.log. The window shows the same lines itself, so
    there is no console handler."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")

    if not any(isinstance(h, logging.FileHandler) for h in log.handlers):
        handler = RotatingFileHandler(
            LOG_PATH, maxBytes=2_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(fmt)
        log.addHandler(handler)

    log.setLevel(level)


def plugin_path_for_config(path: Path) -> str:
    """Path as stored in config.json: always relative to the project folder.

    The folder is meant to be copied to another machine or drive, so an
    absolute path would silently break the chain there. A plugin outside the
    folder keeps a relative path (`../../x.vst3`), which survives as long as
    the neighbouring layout does.
    """
    resolved = (path if path.is_absolute() else ROOT / path).resolve()
    try:
        return resolved.relative_to(ROOT).as_posix()
    except ValueError:
        pass
    try:
        return Path(os.path.relpath(resolved, ROOT)).as_posix()
    except ValueError:
        # Another drive on Windows: no relative path exists, keep it absolute.
        return str(resolved)


def _read_section(path: Path, name: str) -> dict[str, Any]:
    """One config file as a dict; a broken file is moved aside, not fatal."""
    if not path.exists():
        return {}
    # utf-8-sig: tolerate a BOM added by Notepad or PowerShell.
    try:
        with path.open(encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # A hand-edited file must not kill the app: keep the broken one for
        # inspection and start from the defaults.
        log.error("%s is not valid JSON (%s) - using defaults.", name, exc)
        broken = path.with_name(path.name + ".broken")
        try:
            path.replace(broken)
            log.error("The broken file was moved to %s.", broken.name)
        except OSError:
            pass
        return {}
    if not isinstance(data, dict):
        log.warning("%s is not a JSON object - using defaults.", name)
        return {}
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    # Write-then-replace: a crash or power loss during the write must not leave
    # a truncated file behind (both files are rewritten on every change).
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    os.replace(tmp, path)


def load_config() -> dict[str, Any]:
    missing = not CONFIG_PATH.exists()
    if missing:
        log.info("config.json not found - writing defaults.")

    portable = _read_section(CONFIG_PATH, "config.json")
    local = _read_section(LOCAL_CONFIG_PATH, "config.local.json")

    # An older single-file config kept the machine settings next to the chain.
    # Move them out once, so copying config.json alone stays portable. An
    # explicit config.local.json wins over leftovers in the portable file.
    moved = [key for key in LOCAL_KEYS if key in portable]
    for key in moved:
        local.setdefault(key, portable.pop(key))
    if moved:
        log.info("config: moved %s to %s.", ", ".join(moved), LOCAL_CONFIG_PATH.name)

    merged = copy.deepcopy(DEFAULT_CONFIG)
    merged.update(portable)
    merged.update(local)

    changed = missing or bool(moved)

    # A hand-edited config must not stop the app with a KeyError later: drop
    # entries without a path, with a line in the log saying which one.
    plugins = merged.get("plugins")
    if not isinstance(plugins, list):
        log.warning("config: 'plugins' is not a list - ignored.")
        plugins = []
        changed = True
    valid: list[dict[str, Any]] = []
    for number, entry in enumerate(plugins, 1):
        if not isinstance(entry, dict) or not str(entry.get("path", "")).strip():
            log.warning("config: plugin entry #%d has no 'path' - ignored.", number)
            changed = True
            continue
        raw = str(entry["path"]).strip()
        stored = plugin_path_for_config(Path(raw))
        if stored != raw:
            # An absolute path from an older config would break on the next
            # machine, so the chain is rewritten relative to this folder.
            entry["path"] = stored
            changed = True
            if stored.startswith("..") or Path(stored).is_absolute():
                log.warning("config: plugin %s is outside the project folder - "
                            "the chain will break if only the folder is moved.", raw)
        valid.append(entry)
    merged["plugins"] = valid

    changes = migrate_plugin_entries(merged)
    for change in changes:
        log.info("config: %s", change)
    if changes:
        changed = True

    # Older configs kept the trim in "gain_db" next to the plugin list, which
    # let the Gain slider and the Parameters dialog overwrite each other. Move
    # it into the DeeGain entry; the slider's value wins because that is the one
    # that was actually applied to the running stream.
    legacy = merged.pop("gain_db", None)
    if legacy is not None:
        changed = True
        index = gain_plugin_index(merged)
        if index is not None:
            try:
                set_gain_db(merged["plugins"][index], float(legacy))
                log.info("config: gain_db %.1f moved into the DeeGain entry.", float(legacy))
            except (TypeError, ValueError):
                log.warning("config: gain_db %r is not a number - ignored.", legacy)

    if changed:
        try:
            save_config(merged)
        except OSError as exc:
            # A read-only folder must not stop the app: the defaults in memory
            # still work, and the next writable start persists the split.
            log.warning("config: could not write the split config (%s) - continuing.", exc)
    return merged


def save_config(cfg: dict[str, Any]) -> None:
    """Write the portable chain and the machine settings to their own files."""
    local = {key: cfg[key] for key in LOCAL_KEYS if key in cfg}
    portable = {key: value for key, value in cfg.items() if key not in LOCAL_KEYS}
    _write_json(LOCAL_CONFIG_PATH, local)
    _write_json(CONFIG_PATH, portable)


# --------------------------------------------------------------------------- #
# Devices
# --------------------------------------------------------------------------- #
def enum_devices() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(capture devices, playback devices). Each item: name / index / is_default."""
    return minihost.audio_get_capture_devices(), minihost.audio_get_playback_devices()


def find_device(devices: Sequence[dict[str, Any]], wanted: str) -> int | None:
    """Device index by name: exact match first, then substring."""
    if not wanted:
        return None
    want = wanted.casefold().strip()
    for dev in devices:
        if dev["name"].casefold() == want:
            return int(dev["index"])
    for dev in devices:
        if want in dev["name"].casefold():
            return int(dev["index"])
    return None


def default_device(devices: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    for dev in devices:
        if dev.get("is_default"):
            return dev
    return devices[0] if devices else None


def detect_cable(devices: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Pick a virtual cable output, priority order as in MicVST."""
    for pattern in CABLE_PATTERNS:
        for dev in devices:
            if pattern.casefold() in dev["name"].casefold():
                return dev
    return None


def cable_installer() -> Path | None:
    """The VB-Cable setup program shipped in cable/, or None.

    The folder carries the official, unmodified driver pack, so the window can
    install the cable from here instead of sending the user to a download page.
    """
    for candidate in (CABLE_SETUP_X64, CABLE_SETUP_X86):
        if candidate.exists():
            return candidate
    return None


def enumerate_or_die() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    try:
        return enum_devices()
    except Exception as exc:  # noqa: BLE001
        log.error("Could not enumerate audio devices: %s", exc)
        # RuntimeError, not SystemExit(1): the engine shows str(exc) in the
        # window, and "1" is not an error message.
        raise RuntimeError(
            "Could not enumerate audio devices - see logs/micchain.log"
        ) from exc


def resolve_devices(cfg: dict[str, Any]) -> tuple[int, int, str, str]:
    """Device indices plus names. Empty names in config mean auto-detect."""
    capture_devs, playback_devs = enumerate_or_die()

    want_capture = str(cfg.get("capture_device", "")).strip()
    want_playback = str(cfg.get("playback_device", "")).strip()

    capture_index = find_device(capture_devs, want_capture)
    playback_index = find_device(playback_devs, want_playback)

    if capture_index is None:
        fallback = default_device(capture_devs)
        if fallback is None:
            raise RuntimeError("No capture device (microphone) found.")
        if want_capture:
            log.warning("Input '%s' not found - using '%s'.", want_capture, fallback["name"])
        else:
            log.info("No input configured - using default '%s'.", fallback["name"])
        capture_index = int(fallback["index"])

    if playback_index is None:
        fallback = detect_cable(playback_devs) or default_device(playback_devs)
        if fallback is None:
            raise RuntimeError("No playback device found.")
        if want_playback:
            log.warning("Output '%s' not found - using '%s'.", want_playback, fallback["name"])
        else:
            log.info("No output configured - using '%s'.", fallback["name"])
        playback_index = int(fallback["index"])

    # Auto-detected fallbacks are intentionally not written back: the config keeps
    # "" and resolves again on the next start.

    capture_name = next(d["name"] for d in capture_devs if d["index"] == capture_index)
    playback_name = next(d["name"] for d in playback_devs if d["index"] == playback_index)
    return capture_index, playback_index, capture_name, playback_name


# --------------------------------------------------------------------------- #
# Plugins
# --------------------------------------------------------------------------- #
# The three plugins micchain is built around: where they come from, which
# archive holds them, and which folder inside that archive is the bundle.
# sha256 pins the exact archive: a corrupted or replaced download is refused.
PLUGIN_SOURCES: tuple[dict[str, str], ...] = (
    {
        "name": "RNNoise",
        "bundle": "rnnoise.vst3",
        "version": "1.22",
        "archive": "win-rnnoise-v1.22.zip",
        "member": "win-rnnoise/rnnoise.vst3",
        "url": "https://github.com/werman/noise-suppression-for-voice/releases/download/v1.22/win-rnnoise.zip",
        "sha256": "7fc1a031438c27cb5731bdd4b627cc890387752c26436fd7e7b29a9c67cc708e",
        "page": "https://github.com/werman/noise-suppression-for-voice/releases",
        "note": "neural noise suppression, reports 30 ms latency",
    },
    {
        "name": "DeeGain",
        "bundle": "DeeGain.vst3",
        "version": "1.2.1",
        "archive": "DeeGain-1.2.1-win64.zip",
        "member": "VST3/DeeGain.vst3",
        "url": "https://dotec-audio.com/release/?p=DeeGain&o=win",
        "sha256": "8d95d08127b283d69b0483f4cb9150636d84152b4d1f0430d128d814ee48e580",
        "page": "https://dotec-audio.com/deegain.html",
        "note": "gain trim -20..+20 dB, 0 samples latency",
    },
    {
        "name": "elNoise",
        "bundle": "elNoise.vst3",
        "version": "1.2.0",
        "archive": "elNoise-v1.2.0-win64.zip",
        "member": "elNoise.vst3",
        "url": "https://github.com/elem3n7ary/elnoise/releases/download/v1.2.0/elNoise-v1.2.0-win64.zip",
        "sha256": "28f04e57697f93d5555a9eb5e717c725bd95838cdff118b089c401863608b546",
        "page": "https://github.com/elem3n7ary/elnoise/releases",
        "note": "Speex + RNNoise + RNNoise Lite, mono, 10 ms latency",
    },
)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256(path: Path, expected: str) -> None:
    if not expected:
        return
    actual = file_sha256(path)
    if actual.casefold() != expected.casefold():
        raise RuntimeError(
            f"{path.name}: SHA256 mismatch (expected {expected}, got {actual})"
        )


def plugin_present(bundle: str) -> bool:
    return (ROOT / "plugins" / bundle).exists()


def download_file(url: str, target: Path, progress: Callable[[str], None] | None = None,
                  timeout: float = 30.0) -> None:
    """Stream a URL to disk. Kept dependency-free: urllib only."""
    import urllib.request

    target.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "micchain"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        step = max(total // 10, 1) if total else 0
        next_report = step
        with target.open("wb") as fh:
            while chunk := response.read(256 * 1024):
                fh.write(chunk)
                done += len(chunk)
                if progress and step and done >= next_report:
                    progress(f"  {target.name}: {done / 1048576:.1f} MB "
                             f"({100.0 * done / total:.0f}%)")
                    next_report += step


def extract_bundle(archive: Path, member: str, dest: Path) -> None:
    """Copy one bundle folder out of a zip, stripping the archive prefix."""
    import zipfile

    prefix = member.rstrip("/") + "/"
    dest.mkdir(parents=True, exist_ok=True)
    dest_root = dest.resolve()
    with zipfile.ZipFile(archive) as zf:
        names = [n for n in zf.namelist() if n.startswith(prefix)]
        if not names:
            raise RuntimeError(f"{archive.name} does not contain {member}")
        for name in names:
            relative = name[len(prefix):]
            if not relative or relative.endswith("/"):
                continue
            if relative.casefold() == "desktop.ini":   # Windows folder decoration
                continue
            relative_path = Path(relative)
            if relative_path.is_absolute() or ".." in relative_path.parts:
                raise RuntimeError(f"{archive.name}: unsafe path in the archive: {name}")
            out = dest / relative_path
            if not out.resolve().is_relative_to(dest_root):
                raise RuntimeError(f"{archive.name}: path escapes plugins/: {name}")
            out.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(name) as src, out.open("wb") as fh:
                while True:
                    chunk = src.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)


def _bundle_payload(zf: Any, member: str) -> tuple[str, str] | None:
    """(zip entry, path inside the bundle) of the largest .vst3 binary."""
    prefix = member.rstrip("/") + "/"
    candidates = [
        name for name in zf.namelist()
        if name.startswith(prefix)
        and name.casefold().endswith(".vst3")
        and "/contents/" in name.casefold()
    ]
    if not candidates:
        return None
    payload = max(candidates, key=lambda n: zf.getinfo(n).file_size)
    return payload, payload[len(prefix):]


def plugin_up_to_date(source: dict[str, str], dest: Path, archive: Path) -> bool:
    """True when the installed binary is byte-identical to the archive's.

    The moduleinfo.json of the bundled plugins does not carry a usable version
    (RNNoise reports "1" for every release), so the binary itself is compared.
    """
    import zipfile

    if not dest.exists():
        return False
    try:
        with zipfile.ZipFile(archive) as zf:
            payload = _bundle_payload(zf, source["member"])
            if payload is None:
                return True          # cannot tell: keep what is installed
            name, relative = payload
            digest = hashlib.sha256()
            with zf.open(name) as src:
                for chunk in iter(lambda: src.read(1024 * 1024), b""):
                    digest.update(chunk)
        installed = dest / relative
        return installed.exists() and file_sha256(installed) == digest.hexdigest()
    except Exception as exc:  # noqa: BLE001 - broken archive: reinstall
        log.warning("%s: cannot compare the installed bundle (%s) - reinstalling.",
                    source["name"], exc)
        return False


def _ensure_archive(source: dict[str, str], progress: Callable[[str], None],
                    lines: list[str]) -> Path:
    """Local archive for one plugin: repaired when corrupted, fetched if absent."""
    name = source["name"]
    archive = ROOT / "downloads" / source["archive"]
    expected = source.get("sha256", "")

    # A corrupted archive must not be unpacked: move it aside and fetch it
    # again instead of failing forever.
    if archive.exists() and expected and file_sha256(archive) != expected:
        bad = archive.with_name(archive.name + ".bad")
        log.warning("%s: %s has the wrong checksum - downloading it again.",
                    name, archive.name)
        try:
            if bad.exists():
                bad.unlink()
            archive.replace(bad)
        except OSError:
            archive.unlink()

    if not archive.exists():
        lines.append(f"{name}: downloading {source['url']}")
        progress(lines[-1])
        download_file(source["url"], archive, progress)

    verify_sha256(archive, expected)
    return archive


def _ensure_bundle(source: dict[str, str], archive: Path,
                   progress: Callable[[str], None], lines: list[str]) -> None:
    """Unpack one bundle into plugins/, replacing an older copy."""
    name = source["name"]
    bundle = source["bundle"]
    dest = ROOT / "plugins" / bundle

    if plugin_up_to_date(source, dest, archive):
        lines.append(f"{name}: already installed (up to date).")
        progress(lines[-1])
        return

    if dest.exists():
        try:
            shutil.rmtree(dest)
        except OSError as exc:
            raise RuntimeError(
                f"{name}: cannot replace plugins/{bundle} - "
                f"stop the stream and retry ({exc})"
            ) from exc

    lines.append(f"{name}: unpacking {archive.name}")
    progress(lines[-1])
    extract_bundle(archive, source["member"], dest)
    lines.append(f"{name}: installed to plugins/{bundle}")
    progress(lines[-1])


def _disable_legacy_bundle(progress: Callable[[str], None],
                           lines: list[str]) -> None:
    """Rename the old Speex bundle so the host cannot load it next to elNoise."""
    # The old Speex bundle shares its plugin ID with elNoise: keeping both lets
    # the host load whichever it finds first. Rename instead of deleting, so
    # the old file is still there if it is ever needed.
    legacy = ROOT / "plugins" / LEGACY_SPEEX_BUNDLE
    if not (legacy.exists() and (ROOT / "plugins" / ELNOISE_BUNDLE).exists()):
        return
    disabled = legacy.with_name(legacy.name + ".disabled")
    try:
        if disabled.exists():
            disabled.unlink()
        legacy.rename(disabled)
        lines.append(
            f"Speex: old {LEGACY_SPEEX_BUNDLE} renamed to {disabled.name} "
            "(same plugin ID as elNoise)."
        )
        progress(lines[-1])
    except OSError as exc:
        lines.append(
            f"Speex: could not disable {LEGACY_SPEEX_BUNDLE} ({exc}) - "
            f"delete plugins/{LEGACY_SPEEX_BUNDLE} manually."
        )
        progress(lines[-1])


def install_bundled_plugins(progress: Callable[[str], None]) -> list[str]:
    """Make sure all three plugins are unpacked and current in plugins/.

    Uses the archive in downloads/ when it is there, otherwise downloads it.
    Reinstalls when the installed binary differs from the archive (an update),
    so "Download the 3 plugins" also upgrades an older bundle. Returns the log
    lines so the caller can show them; raises on hard errors.
    """
    lines: list[str] = []
    for source in PLUGIN_SOURCES:
        archive = _ensure_archive(source, progress, lines)
        _ensure_bundle(source, archive, progress, lines)
    _disable_legacy_bundle(progress, lines)
    return lines


def bundled_plugins() -> list[Path]:
    """VST3 bundles shipped in plugins/, so the window can offer them by name
    instead of asking for a file path."""
    folder = ROOT / "plugins"
    if not folder.is_dir():
        return []
    found: list[Path] = []
    for entry in sorted(folder.iterdir(), key=lambda p: p.name.casefold()):
        if entry.suffix.casefold() != ".vst3":
            continue
        if entry.is_dir():
            if (entry / "Contents").is_dir():      # bundle layout
                found.append(entry)
        else:
            found.append(entry)                    # single-file plugin
    return found


def monitor_devices() -> tuple[int, int] | None:
    """(capture, playback) pair for monitoring: tap the cable, hear it on the
    speakers. None when that pair does not exist."""
    capture_devs, playback_devs = enum_devices()

    tap = next((d for d in capture_devs if "cable output" in d["name"].casefold()), None)
    if tap is None:
        return None

    # Default speakers, but never the cable itself (that is what we tap).
    speakers = next(
        (d for d in playback_devs
         if d.get("is_default") and "cable" not in d["name"].casefold()),
        None,
    )
    if speakers is None:
        speakers = next(
            (d for d in playback_devs if "cable" not in d["name"].casefold()), None
        )
    if speakers is None:
        return None
    return int(tap["index"]), int(speakers["index"])


def passthrough_plugin() -> Path | None:
    """A plugin that changes nothing but is needed to build a chain.

    minihost refuses an empty chain, so monitoring uses DeeGain at 0 dB: it is
    a zero-latency trim, i.e. an exact pass-through."""
    path = ROOT / "plugins" / "DeeGain.vst3"
    return path if path.exists() else None


def build_plugins(
    cfg: dict[str, Any], stack: ExitStack, sample_rate: float, block_size: int
) -> list[Any]:
    entries = cfg.get("plugins") or []
    if not entries:
        raise RuntimeError("config.json has no plugins in the 'plugins' list.")

    plugins: list[Any] = []
    for number, entry in enumerate(entries, 1):
        raw = str(entry.get("path", "")).strip()
        if not raw:
            raise RuntimeError(f"config.json: plugin entry #{number} has no 'path'.")
        raw_path = Path(raw)
        path = raw_path if raw_path.is_absolute() else (ROOT / raw_path)
        if not path.exists():
            raise RuntimeError(f"Plugin not found: {path}")

        log.info("Plugin: %s", path.name)
        plugin = stack.enter_context(
            minihost.Plugin(
                str(path),
                sample_rate=sample_rate,
                max_block_size=max(block_size, 2048),
            )
        )
        log.info(
            "  %d in / %d out channels, %d parameters, %d samples latency",
            plugin.num_input_channels,
            plugin.num_output_channels,
            plugin.num_params,
            plugin.latency_samples,
        )

        for param_name, value in (entry.get("params") or {}).items():
            try:
                apply_param(plugin, param_name, value)
            except Exception as exc:  # noqa: BLE001 - not fatal, log and go on
                log.warning("  parameter '%s' not applied: %s", param_name, exc)
                continue
            log.info("  parameter '%s' = %s", param_name, value)

        if is_gain_plugin(path):
            # Informational only: the value came from params above, like any
            # other parameter, so nothing is overridden here.
            log.info("  gain = %+.1f dB", gain_db(entry))

        plugins.append(plugin)

    return plugins
