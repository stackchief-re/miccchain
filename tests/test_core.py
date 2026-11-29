"""Unit tests for the pure helpers of main.py: no audio, no Tk, no network."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main as core  # noqa: E402


class FakePlugin:
    """Minimal stand-in for a minihost plugin object."""

    def __init__(self, info=None):
        self._info = info or {}

    def get_param_info(self, index):
        return self._info

    def param_from_text(self, index, text):
        return float(text)


class GainTests(unittest.TestCase):
    def test_conversions_clamp_and_round_trip(self):
        self.assertEqual(core.db_to_param(-20), 0.0)
        self.assertEqual(core.db_to_param(0), 0.5)
        self.assertEqual(core.db_to_param(20), 1.0)
        self.assertEqual(core.db_to_param(-100), 0.0)  # clamped
        self.assertEqual(core.db_to_param(100), 1.0)
        for db in (-20, -12.5, -3, 0, 7.5, 20):
            self.assertAlmostEqual(core.param_to_db(core.db_to_param(db)), db, delta=1e-9)

    def test_gain_entry_and_plugin_detection(self):
        entry = {}
        core.set_gain_db(entry, 0)
        self.assertEqual(entry["params"]["Gain"], "0.5000")  # 4-decimal string
        core.set_gain_db(entry, 6.0)
        self.assertAlmostEqual(core.gain_db(entry), 6.0, delta=1e-3)
        self.assertEqual(core.gain_db({}), 0.0)  # unset
        self.assertEqual(core.gain_db({"params": {"Gain": "abc"}}), 0.0)  # garbage
        self.assertTrue(core.is_gain_plugin(Path("DeeGain.vst3")))
        self.assertTrue(core.is_gain_plugin(Path("deegain.VST3")))  # case-insensitive
        self.assertFalse(core.is_gain_plugin(Path("rnnoise.vst3")))
        chain = {"plugins": [{"path": "plugins/rnnoise.vst3"}, {"path": "plugins/DeeGain.vst3"}]}
        self.assertEqual(core.gain_plugin_index(chain), 1)
        self.assertIsNone(core.gain_plugin_index({"plugins": [{"path": "plugins/rnnoise.vst3"}]}))
        self.assertIsNone(core.gain_plugin_index({"plugins": []}))


class DeviceTests(unittest.TestCase):
    def test_find_and_default_device(self):
        devices = [{"name": "Mic (USB)", "index": 0}, {"name": "Mic", "index": 1}]
        self.assertEqual(core.find_device(devices, "Mic"), 1)  # exact wins
        self.assertEqual(core.find_device(devices, "usb"), 0)  # substring
        self.assertIsNone(core.find_device(devices, "speakers"))
        self.assertIsNone(core.find_device(devices, ""))
        self.assertEqual(core.default_device([{"index": 0}, {"index": 1, "is_default": True}])["index"], 1)
        self.assertEqual(core.default_device([{"index": 0}])["index"], 0)
        self.assertIsNone(core.default_device([]))

    def test_detect_cable_follows_priority(self):
        devices = [
            {"name": "Line 1 (Virtual Audio Cable)", "index": 3},
            {"name": "VoiceMeeter Input (VAIO)", "index": 2},
            {"name": "VB-Audio Hi-Fi Cable", "index": 1},
            {"name": "CABLE Input (VB-Audio Virtual Cable)", "index": 0},
        ]
        self.assertEqual(core.detect_cable(devices)["name"], "CABLE Input (VB-Audio Virtual Cable)")
        self.assertIsNone(core.detect_cable([{"name": "Speakers", "index": 0}]))


class ParamFromValueTests(unittest.TestCase):
    def test_boolean_words_numeric_text_and_broken_info(self):
        for info in ({"is_boolean": True}, {"num_steps": 2}):
            plugin = FakePlugin(info)
            for text in ("On", "true", "YES", "1"):
                self.assertEqual(core.param_from_value(plugin, 0, text), 1.0)
            for text in ("Off", "false", "no", "0"):
                self.assertEqual(core.param_from_value(plugin, 0, text), 0.0)
        self.assertAlmostEqual(core.param_from_value(FakePlugin({"num_steps": 100}), 0, "0.6"), 0.6)

        class Raising(FakePlugin):
            def get_param_info(self, index):
                raise RuntimeError("no info")

        self.assertAlmostEqual(core.param_from_value(Raising(), 0, "0.6"), 0.6)


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.config_path = self.tmp / "config.json"
        self.local_path = self.tmp / "config.local.json"
        # Never touch the real config files or the real project folder.
        for name, value in (("CONFIG_PATH", self.config_path),
                            ("LOCAL_CONFIG_PATH", self.local_path),
                            ("ROOT", self.tmp)):
            patcher = mock.patch.object(core, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, path, data, encoding="utf-8"):
        text = data if isinstance(data, str) else json.dumps(data)
        path.write_text(text, encoding=encoding)

    @staticmethod
    def read(path):
        return json.loads(path.read_text(encoding="utf-8"))

    @property
    def portable_defaults(self):
        return {k: v for k, v in core.DEFAULT_CONFIG.items() if k not in core.LOCAL_KEYS}

    @property
    def local_defaults(self):
        return {k: v for k, v in core.DEFAULT_CONFIG.items() if k in core.LOCAL_KEYS}

    def test_missing_files_write_defaults_split(self):
        cfg = core.load_config()
        self.assertEqual(cfg, core.DEFAULT_CONFIG)
        self.assertEqual(self.read(self.config_path), self.portable_defaults)
        self.assertEqual(self.read(self.local_path), self.local_defaults)

    def test_bad_portable_json_falls_back_to_defaults(self):
        self.write(self.config_path, "[]")  # not an object
        self.assertEqual(core.load_config(), core.DEFAULT_CONFIG)
        self.write(self.config_path, "{ not json")  # broken
        self.assertEqual(core.load_config(), core.DEFAULT_CONFIG)
        self.assertFalse(self.config_path.exists())
        self.assertTrue((self.tmp / "config.json.broken").exists())

    def test_bad_local_json_falls_back_to_defaults(self):
        self.write(self.local_path, "{ not json")
        self.assertEqual(core.load_config(), core.DEFAULT_CONFIG)
        self.assertTrue((self.tmp / "config.local.json.broken").exists())

    def test_invalid_plugins_are_dropped(self):
        self.write(self.config_path, {"plugins": "nope"})
        self.assertEqual(core.load_config()["plugins"], [])
        self.write(self.config_path, {"plugins": ["x", {}, {"path": ""}, {"path": "plugins/a.vst3"}]})
        self.assertEqual(core.load_config()["plugins"], [{"path": "plugins/a.vst3"}])

    def test_utf8_bom_is_accepted(self):
        self.write(self.config_path, json.dumps({"sample_rate": 44100}), encoding="utf-8-sig")
        self.assertEqual(core.load_config()["sample_rate"], 44100)

    def test_old_single_file_is_split(self):
        self.write(self.config_path, {
            "sample_rate": 44100,
            "buffer_frames": 960,
            "capture_device": "Mic",
            "playback_device": "CABLE Input",
            "monitor": True,
            "plugins": [{"path": "plugins/rnnoise.vst3", "params": {}}],
        })
        cfg = core.load_config()
        self.assertEqual(cfg["buffer_frames"], 960)
        self.assertTrue(cfg["monitor"])
        # The portable file is clean, the machine settings live in their own file.
        self.assertEqual(sorted(self.read(self.config_path)), ["plugins"])
        local = self.read(self.local_path)
        self.assertEqual(local["capture_device"], "Mic")
        self.assertEqual(local["buffer_frames"], 960)
        self.assertTrue(local["monitor"])

    def test_local_file_wins_over_leftovers(self):
        self.write(self.config_path, {"buffer_frames": 240, "plugins": []})
        self.write(self.local_path, {"buffer_frames": 960})
        self.assertEqual(core.load_config()["buffer_frames"], 960)
        self.assertNotIn("buffer_frames", self.read(self.config_path))

    def test_save_config_splits_keys(self):
        cfg = dict(core.DEFAULT_CONFIG)
        cfg["buffer_frames"] = 960
        cfg["plugins"] = [{"path": "plugins/rnnoise.vst3", "params": {}}]
        core.save_config(cfg)
        self.assertEqual(self.read(self.local_path)["buffer_frames"], 960)
        self.assertNotIn("buffer_frames", self.read(self.config_path))
        self.assertEqual(self.read(self.config_path)["plugins"], cfg["plugins"])


class PluginPathTests(unittest.TestCase):
    def test_inside_folder_is_relative(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "plugins" / "x.vst3"
            path.parent.mkdir()
            path.write_bytes(b"")
            with mock.patch.object(core, "ROOT", root):
                self.assertEqual(core.plugin_path_for_config(path), "plugins/x.vst3")

    def test_outside_folder_keeps_a_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "app"
            root.mkdir()
            outside = base / "shared" / "x.vst3"
            outside.parent.mkdir()
            outside.write_bytes(b"")
            with mock.patch.object(core, "ROOT", root):
                stored = core.plugin_path_for_config(outside)
            self.assertTrue(stored.startswith(".."), stored)
            self.assertEqual((root / stored).resolve(), outside.resolve())

    def test_another_drive_keeps_an_absolute_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            outside = Path("C:/shared/x.vst3")
            with mock.patch.object(core, "ROOT", root), \
                    mock.patch("main.os.path.relpath", side_effect=ValueError("different drive")):
                stored = core.plugin_path_for_config(outside)
            self.assertEqual(stored, str(outside.resolve()))

    def test_absolute_plugin_path_is_made_relative_on_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugins").mkdir()
            (root / "plugins" / "x.vst3").write_bytes(b"")
            config = root / "config.json"
            config.write_text(json.dumps({
                "plugins": [{"path": str(root / "plugins" / "x.vst3"), "params": {}}],
            }), encoding="utf-8")
            with mock.patch.object(core, "ROOT", root), \
                    mock.patch.object(core, "CONFIG_PATH", config), \
                    mock.patch.object(core, "LOCAL_CONFIG_PATH", root / "config.local.json"):
                cfg = core.load_config()
            self.assertEqual(cfg["plugins"][0]["path"], "plugins/x.vst3")


class MigrationTests(unittest.TestCase):
    def test_speex_redirect_skips_other_plugins(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "plugins" / "elNoise.vst3").mkdir(parents=True)
            cfg = {"plugins": [{"path": "plugins/SpeexNoiseSuppression.vst3", "params": {}}]}
            with mock.patch.object(core, "ROOT", root):
                changes = core.migrate_plugin_entries(cfg)
            entry = cfg["plugins"][0]
            self.assertEqual(entry["path"], "plugins/elNoise.vst3")
            self.assertEqual(entry["params"]["Method"], "Speex")
            self.assertEqual(len(changes), 1)
            other = {"plugins": [{"path": "plugins/rnnoise.vst3", "params": {}}]}
            with mock.patch.object(core, "ROOT", root):
                self.assertEqual(core.migrate_plugin_entries(other), [])
            self.assertEqual(other["plugins"][0]["path"], "plugins/rnnoise.vst3")

    def test_legacy_gain_db_moves_into_deegain_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / "config.json"
            path.write_text(
                json.dumps({"gain_db": 6.0, "plugins": [{"path": "plugins/DeeGain.vst3", "params": {}}]}),
                encoding="utf-8",
            )
            with mock.patch.object(core, "ROOT", root), \
                    mock.patch.object(core, "CONFIG_PATH", path), \
                    mock.patch.object(core, "LOCAL_CONFIG_PATH", root / "config.local.json"):
                cfg = core.load_config()
            self.assertNotIn("gain_db", cfg)
            self.assertAlmostEqual(core.gain_db(cfg["plugins"][0]), 6.0, delta=1e-3)
            self.assertNotIn("gain_db", json.loads(path.read_text(encoding="utf-8")))


if __name__ == "__main__":
    unittest.main()
