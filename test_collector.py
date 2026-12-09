import io
import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.error
from unittest.mock import patch

import budget
import collector
import engine


def post(pid, age=60):
    return {
        "id": str(pid), "author_id": "123", "text": "test news " + str(pid),
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - age)),
        "public_metrics": {"retweet_count": 2, "quote_count": 1, "impression_count": 80},
    }


class CollectorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "test.db")
        engine.init(self.path)
        self.config = {"bearer": "test-only", "sources": [{"handle": "Official", "kind": "official"}],
                       "daily_limit": 25, "cap_mills": 5000}
        self.stop = threading.Event()
        self.client = collector.Collector(self.config, self.path)

    def lookup(self, query, values=()):
        with sqlite3.connect(self.path) as db:
            return db.execute(query, values).fetchall()

    def test_empty_queries_use_no_post_credits_or_expansions(self):
        now = 1800000000
        with patch("collector.time.time", return_value=now), patch.object(
                self.client, "_json", return_value={"meta": {"result_count": 0}}) as api:
            delay = self.client._poll_cycle(self.stop)
        self.assertEqual(delay, 12)
        self.assertEqual(api.call_args.kwargs["params"]["end_time"], engine._iso(now - 20))
        path = api.call_args.args[0]
        params = api.call_args.kwargs["params"]
        self.assertEqual(path, "tweets/search/recent")
        self.assertNotIn("expansions", params)
        self.assertEqual(params["max_results"], 10)
        self.assertEqual(budget.status(self.path)["used_mills"], 0)

    def test_reservation_precedes_network_and_persists_uncertain_result(self):
        def drop(*args, **kwargs):
            self.assertEqual(budget.status(self.path)["pending_mills"], 50)
            raise TimeoutError()
        with patch.object(self.client, "_json", side_effect=drop):
            with self.assertRaises(TimeoutError):
                self.client._poll_cycle(self.stop)
        self.assertEqual(budget.status(self.path)["pending_mills"], 50)
        self.assertIsNotNone(self.lookup("SELECT until FROM collector_poll")[0][0])
        with patch.object(self.client, "_json", return_value={}):
            with self.assertRaises(collector.CollectionError):
                self.client._poll_cycle(self.stop)
        self.assertEqual(budget.status(self.path)["pending_mills"], 100)

    def test_budget_stops_request_and_does_not_advance_cursor(self):
        budget.reserve(self.path, 4951, "test")
        with patch.object(self.client, "_json") as api, self.assertRaises(budget.BudgetError):
            self.client._poll_cycle(self.stop)
        api.assert_not_called()
        self.assertIsNotNone(self.lookup("SELECT until FROM collector_poll")[0][0])

    def test_pagination_survives_process_restart(self):
        rows = [post(i) for i in range(25, 15, -1)]
        first = {"data": rows, "meta": {"result_count": 10, "oldest_id": "16", "next_token": "page2"}}
        with patch.object(self.client, "_json", return_value=first):
            self.client._poll_cycle(self.stop)
        upper = self.lookup("SELECT until FROM collector_poll")[0][0]
        restarted = collector.Collector(self.config, self.path)
        with patch.object(restarted, "_json", return_value={"data": [post(15)], "meta": {"result_count": 1}}) as api:
            restarted._poll_cycle(self.stop)
        self.assertEqual(api.call_args.kwargs["params"]["until_id"], "16")
        self.assertNotIn("end_time", api.call_args.kwargs["params"])
        self.assertEqual(self.lookup("SELECT since,until,before_id FROM collector_poll"), [(upper, None, None)])
        self.assertEqual(self.lookup("SELECT COUNT(*) FROM posts"), [(11,)])
        self.assertEqual(restarted.status()["usage"], 11)
        self.assertEqual(budget.status(self.path)["used_mills"], 55)

    def test_seven_day_gap_visible_on_recovery(self):
        with sqlite3.connect(self.path) as db:
            db.execute("INSERT INTO collector_poll(handle,since) VALUES(?,?)", ("official", time.time()-9*86400))
        with patch.object(self.client, "_json", return_value={"meta": {"result_count": 0}}):
            self.client._poll_cycle(self.stop)
        self.assertIn("七天", self.client.status()["stream"])
        self.assertTrue(self.lookup("SELECT gap_at FROM collector_poll")[0][0])

    def test_daily_limit_pauses_news_but_same_day_sample_is_still_allowed(self):
        row = post(99, age=310)
        # No initial five-minute snapshot: simulate first observing this post shortly after publication.
        engine.ingest(self.path, row, self.config["sources"][0], observed_at=time.time()-309)
        self.client._admit(["99"] + [str(i) for i in range(20)])
        with patch.object(self.client, "_json", return_value={"data": [row]}) as api:
            self.client._poll_cycle(self.stop)
            api.assert_not_called()
            self.client._sample_cycle(self.stop)
        self.assertEqual(api.call_args.args[0], "tweets")
        self.assertEqual(self.client.status()["usage"], 21)
        self.assertEqual(budget.status(self.path)["used_mills"], 5)
        self.assertEqual(engine.due(self.path), [])

    def test_404_resource_level_errors_do_not_invent_samples(self):
        row = post(89, age=310)
        engine.ingest(self.path, row, self.config["sources"][0], observed_at=time.time()-309)
        with patch.object(self.client, "_json", return_value={"errors": [{"resource_id": "89"}]}) as api:
            self.client._sample_cycle(self.stop)
            self.client._sample_cycle(self.stop)
        self.assertEqual(api.call_count, 1)
        self.assertEqual(engine.due(self.path), ["89"])

    def test_foreign_stream_rule_never_modified(self):
        with patch.object(self.client, "_json", return_value={"data": [{"id": "7", "value": "hello", "tag": "other"}]}) as api:
            with self.assertRaises(collector.CollectionError):
                self.client._sync_rules(self.stop)
        self.assertEqual(api.call_count, 1)
        self.assertNotIn("body", api.call_args.kwargs)

    def test_resync_keeps_matching_owned_rule(self):
        existing = [{"tag": self.client.prefix + "official", "value": "from:official -is:retweet -is:reply", "id": "9"}]
        with patch.object(self.client, "_json", return_value={"data": existing}) as api:
            self.client._sync_rules(self.stop)
        self.assertEqual(api.call_count, 1)
        restarted = collector.Collector(self.config, self.path)
        self.assertEqual(restarted.prefix, self.client.prefix)

    def test_stream_requires_provider_cap_and_discovers_author_from_own_tag(self):
        with self.assertRaises(ValueError):
            collector.Collector(dict(self.config, mode="stream"), self.path)
        client = collector.Collector(dict(self.config, mode="stream", provider_capped=True), self.path)
        client._handle_message({"data": post(42), "matching_rules": [{"tag": client.prefix+"official"}]})
        self.assertEqual(self.lookup("SELECT id,handle FROM posts"), [("42", "official")])

    def test_provider_error_safe_and_retry_header_honored(self):
        raw = json.dumps({"type": "https://api.x.com/2/problems/credits-depleted", "detail": "private!"}).encode()
        err = urllib.error.HTTPError("https://example.invalid", 402, "private!", {}, io.BytesIO(raw))
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(collector.CollectionError) as ctx:
                self.client._open("tweets")
        self.assertIn("credits-depleted", str(ctx.exception))
        self.assertNotIn("private", str(ctx.exception))
        self.assertGreaterEqual(collector.retry_delay({"Retry-After": "120"}), 120)

    def test_group_poll_by_verified_author_and_durable_pagination(self):
        cfg = dict(self.config, group_poll=True, sources=self.config["sources"] + [{"handle":"Peer", "kind":"peer"}])
        client = collector.Collector(cfg, self.path)
        # The lookup result's order intentionally differs from the requested handles.
        lookup = {"data":[{"id":"321","username":"PEER"}, {"id":"123","username":"Official"}]}
        one, two = post(24), dict(post(22), author_id="321")
        page = {"data":[one,two], "meta":{"result_count":2,"next_token":"next","oldest_id":"22"}}
        with patch.object(client,"_json",side_effect=[lookup,page]) as api:
            client._poll_cycle(self.stop)
        self.assertEqual(["users/by","tweets/search/recent"],[c.args[0] for c in api.call_args_list])
        self.assertEqual({"usernames":"official,peer"},api.call_args_list[0].kwargs["params"])
        first = api.call_args_list[1].kwargs["params"]
        self.assertEqual("(from:official OR from:peer) -is:retweet -is:reply", first["query"])
        self.assertNotIn("expansions",first)
        self.assertEqual(10, first["max_results"])
        self.assertEqual([("22","peer"),("24","official")],self.lookup("SELECT id,handle FROM posts ORDER BY id"))
        self.assertEqual(30,budget.status(self.path)["used_mills"])
        restarted = collector.Collector(dict(cfg,sources=list(reversed(cfg["sources"]))),self.path)
        with patch.object(restarted,"_json",return_value={"meta":{"result_count":0}}) as api:
            restarted._poll_cycle(self.stop)
        self.assertEqual(1,api.call_count)
        self.assertEqual("22",api.call_args.kwargs["params"]["until_id"])
        self.assertEqual([(None,None)], self.lookup("SELECT until,before_id FROM collector_poll"))

    def test_group_negative_cache_and_unknown_author_never_credited(self):
        cfg = dict(self.config, group_poll=True, sources=self.config["sources"] + [{"handle":"Missing","kind":"peer"}])
        client = collector.Collector(cfg,self.path)
        lookup = {"data":[{"id":"123","username":"official"}], "errors":[{"value":"missing"}]}
        page = {"data":[dict(post(77),author_id="999")], "meta":{"result_count":1}}
        with patch.object(client,"_json",side_effect=[lookup,page]):
            client._poll_cycle(self.stop)
        self.assertEqual([],self.lookup("SELECT handle FROM posts"))
        self.assertIn("作者 ID 未匹配",client.status()["stream"])
        self.assertIn("@missing",client.status()["stream"])
        with patch.object(client,"_json") as api:
            groups, missing = client._queries(time.time())
            self.assertEqual(["missing"], missing)
            self.assertEqual(["official"], groups[0][2])
            api.assert_not_called()
        self.assertEqual(15,budget.status(self.path)["used_mills"])

    def test_groups_fit_operator_limit_and_use_exact_membership(self):
        entries=[{"handle":"abcdefghijklm%02d"%i,"kind":"peer"} for i in range(60)]
        client=collector.Collector(dict(self.config,group_poll=True,sources=entries),self.path)
        with sqlite3.connect(self.path) as db:
            db.executemany("INSERT INTO collector_authors VALUES(?,?,?)",
                           [(source["handle"], str(i+1), time.time()) for i,source in enumerate(entries)])
        groups, missing=client._queries(time.time())
        self.assertFalse(missing)
        self.assertGreater(len(groups),1)
        self.assertEqual(60, sum(len(handles) for _,_,handles,_ in groups))
        for key, expression,handles,ids in groups:
            self.assertLessEqual(len(expression),512)
            self.assertEqual(set(handles),set(ids.values()))
            self.assertTrue(all(h+"=" in key for h in handles))

    def test_forbidden_identity_lookup_falls_back_to_one_handle_per_request(self):
        client = collector.Collector(dict(self.config, group_poll=True, sources=self.config["sources"] +
                                         [{"handle":"Peer","kind":"peer"}]), self.path)
        refusal = collector.CollectionError("access denied", http_status=403)
        rows = {"meta":{"result_count":0}}
        with patch.object(client,"_json",side_effect=[refusal,rows,rows]) as api:
            client._poll_cycle(self.stop)
            client._poll_cycle(self.stop)
        self.assertEqual(["users/by","tweets/search/recent","tweets/search/recent"],
                         [call.args[0] for call in api.call_args_list])
        self.assertEqual("from:peer -is:retweet -is:reply",api.call_args.kwargs["params"]["query"])
        self.assertIn("逐个信源", client.status()["stream"])
        self.assertEqual(0,budget.status(self.path)["used_mills"])

    def test_definitive_http_rejection_releases_search_and_user_reservations(self):
        for path in ("users/by","tweets/search/recent"):
            raw=urllib.error.HTTPError("https://api.x.com",402,"credits",{},io.BytesIO(b"{}"))
            with patch("urllib.request.urlopen",side_effect=raw), self.assertRaises(collector.CollectionError):
                self.client._paid_json(path,{},50,"test")
            self.assertEqual(0,budget.status(self.path)["used_mills"])

    def test_terminal_failure_stops_workers(self):
        with patch.object(self.client, "_json", side_effect=collector.CollectionError("test failure")):
            worker = threading.Thread(target=self.client.run, args=(self.stop,), daemon=True)
            worker.start()
            worker.join(3)
        self.assertFalse(worker.is_alive())
        self.assertEqual(self.client.status()["state"], "error")
        self.assertEqual(self.client.status()["message"], "test failure")


if __name__ == "__main__":
    unittest.main()
