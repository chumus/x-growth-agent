import tempfile
import unittest
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app
import local_settings


class PrivateAccessTests(unittest.TestCase):
    def test_serve_backend_requires_owner_even_for_loopback_host(self):
        handler = object.__new__(app.Handler)
        handler.server = SimpleNamespace(server_port=18877,private_host="mac.example.ts.net",private_login="owner@example.test")
        handler.send = Mock()
        for host in ("127.0.0.1:18877","mac.example.ts.net","unexpected.example"):
            for login in (None,"other@example.test","owner@example.test"):
                with self.subTest(host=host,login=login):
                    handler.headers = Message()
                    handler.headers["Host"] = host
                    if login:
                        handler.headers["Tailscale-User-Login"] = login
                    self.assertEqual(handler.guarded(), host!="unexpected.example" and login==handler.server.private_login)


class RuntimeContracts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for target, name, value in [
            (app, "STATE", root), (app, "LIVE", root / "live.db"),
            (app, "DEMO", root / "demo.db"), (local_settings, "STATE", root),
        ]:
            override = patch.object(target, name, value)
            override.start()
            self.addCleanup(override.stop)
        workers = patch("app.threading.Thread.start")
        workers.start()
        self.addCleanup(workers.stop)
        self.runtime = app.Runtime(app.DASH_PORT)

    def test_archive_reads_local_data_and_keeps_demo_posts_out_of_live_views(self):
        with patch("socket.socket.connect", side_effect=AssertionError("unexpected network read")):
            live = self.runtime.state(False, archive=True)
            demo = self.runtime.state(True, archive=True)
        self.assertFalse(live["data"]["own"]["posts"])
        self.assertFalse(live["data"]["peers"])
        self.assertTrue(demo["data"]["own"]["posts"])
        self.assertTrue(demo["data"]["peers"])
        self.assertEqual(live["budget"]["used_mills"], 0)

    def test_paid_background_switches_cannot_be_enabled(self):
        for key in ("enabled","own_enabled"):
            with self.assertRaisesRegex(ValueError,"仅支持手动"):
                self.runtime.setting({key:True})
            self.assertFalse(self.runtime.config[key])
