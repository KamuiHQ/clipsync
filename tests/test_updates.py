"""No network, installation, real profile or clipboard."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipsync as cs


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.requests = []
        self.digest = hashlib.sha256(b"installer").hexdigest()
        self.version = "99.0"

        def fetch(url, dest):
            self.requests.append(dest.name)
            if dest.name == "latest.json":
                dest.write_text(json.dumps({"version": self.version, "files": {
                    cs.update_asset(): self.digest}}), encoding="utf-8")
            else:
                dest.write_bytes(b"installer")

        m = patch.multiple(cs, APP_DIR=root, UPDATE_STATE=root/"update.json",
                           UPDATE_REPLY=root/"update.reply", UPDATE_REQUEST=root/"update.request",
                           WIN=True, MAC=False, fetch=fetch, send_ui=lambda cmd: None)
        m.start()
        self.addCleanup(m.stop)
        self.u = cs.Updater(None)
        self.installs = []
        self.u._install_win = self.installs.append
        self.u._install_mac = lambda f, folder: self.installs.append(f)

    def reply(self, action):
        token = cs.update_status()["offer"]["id"]
        self.assertTrue(cs.WebApi.reply_update(None, token, action))
        self.u.answer()
        self.assertFalse(cs.WebApi.reply_update(None, token, action))

    def test_later(self):
        self.u.check()
        self.reply("later")
        self.u.check()
        self.assertIsNone(cs.update_status()["offer"])
        self.u.check(True)
        self.assertEqual(self.requests, ["latest.json"]*3)
        self.reply("install")
        self.assertEqual(len(self.installs), 1)

    def test_stale_and_restart(self):
        self.u.check(True)
        old = cs.update_status()["offer"]["id"]
        self.u.check(True)
        self.assertFalse(cs.WebApi.reply_update(None, old, "install"))
        self.u._after_restart()
        self.assertIsNone(cs.update_status()["offer"])
        self.assertEqual(self.requests, ["latest.json"]*2)

    def test_mac(self):
        with patch.multiple(cs, MAC=True, WIN=False):
            self.u.check()
            self.assertEqual(self.requests, ["latest.json"])
            self.reply("install")
            self.assertEqual(self.installs[0].name, cs.update_asset())

    def test_bad_download(self):
        self.digest = "0"*64
        self.u.check()
        with self.assertRaises(cs.UpdateError):
            self.reply("install")
        self.assertFalse(self.installs)

    def test_current(self):
        self.version = cs.VERSION
        self.u.check()
        self.assertIsNone(cs.update_status()["offer"])
        self.assertFalse(self.installs)


if __name__ == "__main__":
    unittest.main()
