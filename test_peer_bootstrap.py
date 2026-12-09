import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import budget
import engine
import peer_bootstrap
from collector import CollectionError, Collector


class BootstrapTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "peer.db"
        self.config = {"bearer": "fake", "sources": [{"handle": "peer" + str(i), "kind": "peer"}
                                                     for i in range(4)], "daily_limit": 40}

    def test_fixed_ages_limit_and_one_time_window(self):
        def response(client, path, params):
            self.assertEqual(path, "tweets/search/recent")
            self.assertEqual(params["max_results"], 10)
            self.assertNotIn("expansions", params)
            self.assertIn("-is:reply", params["query"])
            handle = params["query"].split(" ")[0].split(":")[1]
            def post(idx, hours):
                return {"id": handle[-1] + str(idx), "text": "科普", "created_at": engine._iso(time.time()-hours*3600),
                        "author_id": handle, "public_metrics": {"impression_count": 9, "retweet_count": 2}}
            return {"data": [post(1, 25), post(2, 22)], "meta": {"result_count": 2}}
        with patch.object(Collector, "_json", response):
            report = peer_bootstrap.bootstrap(self.path, self.config)
            again = peer_bootstrap.bootstrap(self.path, self.config)
        self.assertEqual((report["attempted"], report["saved"], again["attempted"]), (3, 3, 0))
        self.assertEqual(budget.status(self.path)["used_mills"], 30)
        dashboard = engine.dashboard(self.path)
        self.assertEqual(len(dashboard["signals"]), 0)
        self.assertEqual(sum(r["mature"] for r in dashboard["peers"]), 3)
        self.assertEqual({p["handle"] for p in dashboard["peers"]}, {"peer0", "peer1", "peer2"})

    def test_429_retains_budget_delays_retry_and_stops(self):
        with patch.object(Collector, "_json", side_effect=CollectionError("X 限流", retry=1000)) as fake:
            result = peer_bootstrap.bootstrap(self.path, self.config)
            next_run = peer_bootstrap.bootstrap(self.path, self.config)
            self.assertEqual(fake.call_count, 1)
        self.assertEqual((result["state"], next_run["state"]), ("paused", "paused"))
        self.assertEqual(budget.status(self.path)["pending_mills"], 50)

    def test_hard_cap_and_daily_gate(self):
        self.config["cap_mills"] = 49
        with patch.object(Collector, "_json", side_effect=AssertionError("unexpected network")):
            self.assertEqual(peer_bootstrap.bootstrap(self.path, self.config)["state"], "paused")
        self.config["daily_limit"] = 5
        with patch.object(Collector, "_json", side_effect=AssertionError("unexpected network")):
            self.assertEqual(peer_bootstrap.bootstrap(self.path, self.config)["state"], "paused")


if __name__ == "__main__":
    unittest.main()
