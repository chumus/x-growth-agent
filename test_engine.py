import tempfile
import unittest
import sqlite3
from pathlib import Path

import engine


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "events.sqlite"
        engine.init(self.path)
        self.now = 1800000000
        self.source = {"handle": "Example", "name": "示例作者", "kind": "peer"}

    def post(self, ident, created, text=None, metrics=None, source=None, urls=(), observed=None):
        post = {"id": str(ident), "created_at": engine._iso(created), "text": text or str(ident),
                "author_id": (source or self.source)["handle"], "public_metrics": metrics or {},
                "entities": {"urls": [{"expanded_url": url} for url in urls]}}
        engine.ingest(self.path, post, source or self.source, created if observed is None else observed)
        return post

    def test_distinct_stage_and_late_recovery(self):
        self.post("a", self.now)
        self.assertEqual(engine.due(self.path, self.now + 299), [])
        self.assertEqual(engine.due(self.path, self.now + 390), ["a"])
        self.assertFalse(engine.sample(self.path, "a", {}, self.now + 800))
        self.assertEqual(engine.due(self.path, self.now + 920), ["a"])
        self.assertTrue(engine.sample(self.path, "a", {"retweet_count": 5}, self.now + 920))
        self.assertFalse(engine.sample(self.path, "a", {"retweet_count": 15}, self.now + 925))
        self.assertEqual(engine.due(self.path, self.now + 926), [])
        signal = engine.dashboard(self.path, self.now + 926)["signals"][0]
        self.assertEqual(signal["state"], "warming")
        self.assertIsNone(signal["rate"])

    def test_news_grouping_evidence_and_independent_urls(self):
        official = dict(self.source, handle="Lab", kind="official")
        first = self.post(201, self.now, "发布", source=official, urls=("https://lab.test/releases/v1?utm_id=9",))
        self.post(202, self.now + 1, "转述，同时提出未经证实的额外猜想", urls=("https://lab.test/releases/v1",))
        self.post(203, self.now + 2, "第二条事件", urls=("https://lab.test/releases/v2",))
        self.post(204, self.now + 3, "二者汇总", urls=("https://lab.test/releases/v1", "https://lab.test/releases/v2"))
        self.post(205, self.now + 4, "主页链接", urls=("https://lab.test/",))
        self.post(206, self.now + 5, "另一条事件", urls=("https://lab.test/",))
        self.assertFalse(engine.ingest(self.path, first, official, self.now + 5))
        news = engine.dashboard(self.path)["news"]
        self.assertEqual(len(news), 5)
        group = next(n for n in news if n["source_count"] == 2)
        self.assertEqual(group["id"], "201")
        self.assertEqual(group["kind"], "official")
        self.assertIn("猜想", next(s for s in group["sources"] if s["id"] == "202")["text"])

    def test_late_discovery_cannot_invent_early_rate(self):
        self.post(1, self.now, metrics={"retweet_count": 6, "quote_count": 0}, observed=self.now + 310)
        engine.sample(self.path, "1", {"retweet_count": 10, "quote_count": 0}, self.now + 945)
        data = engine.dashboard(self.path, self.now + 946)["signals"][0]
        self.assertEqual(data["stage"], 15)
        self.assertAlmostEqual(data["rate"], 4 * 60 / 635)
        self.assertEqual(data["state"], "warming")

    def test_author_matched_alert_rates(self):
        for i in range(6):
            when = self.now + i * 2500
            self.post(i, when, metrics={"retweet_count": 2, "quote_count": 0})
            engine.sample(self.path, i, {"retweet_count": 15 if i == 5 else 4, "quote_count": 1}, when + 350)
        dashboard = engine.dashboard(self.path, when + 351)
        hot = dashboard["signals"][0]
        self.assertEqual(hot["id"], "5")
        self.assertEqual(hot["state"], "hot")
        self.assertEqual(hot["baseline_n"], 5)
        self.assertAlmostEqual(hot["baseline"], 3 * 60 / 350)
        self.assertAlmostEqual(hot["ratio"], 14 / 3)
        self.assertEqual(dashboard["signals"][-1]["baseline_n"], 0)

    def test_own_repeated_points_do_not_double_count_and_missing_stays_null(self):
        p = {"id": "100", "conversation_id": "100", "text": "早上好", "created_at": engine._iso(self.now - 500),
             "public_metrics": {"impression_count": 10}}
        engine.save_own(self.path, p, self.now - 400)
        p.update(public_metrics={"impression_count": 40}, non_public_metrics={"url_link_clicks": 0})
        engine.save_own(self.path, p, self.now - 200)
        engine.save_own(self.path, dict(p, id="200", conversation_id="200", public_metrics={}), self.now - 100)
        engine.save_followers(self.path, 12, self.now - 100)
        own = engine.dashboard(self.path, self.now)["own"]
        self.assertIsNone(own["net_followers"])
        self.assertEqual(own["post_count"], 2)
        self.assertEqual(own["impressions"], 40)
        self.assertEqual(own["coverage"]["impressions"], 1)
        self.assertEqual(own["link_clicks"], 0)
        self.assertIsNone(own["profile_clicks"])
        engine.save_followers(self.path, 10, self.now)
        self.assertEqual(engine.dashboard(self.path, self.now)["own"]["net_followers"], -2)

    def test_public_refresh_preserves_private_capture_time(self):
        p = {"id": "100", "conversation_id": "100", "text": "早上好", "created_at": engine._iso(self.now - 500),
             "public_metrics": {"impression_count": 10},
             "non_public_metrics": {"engagements": 4, "user_profile_clicks": 0}}
        engine.save_own(self.path, p, self.now - 200)
        p.pop("non_public_metrics")
        engine.save_own(self.path, p, self.now - 200)
        p["public_metrics"]["impression_count"] = 30
        engine.save_own(self.path, p, self.now)
        result = engine.dashboard(self.path, self.now)["own"]
        self.assertEqual(result["posts"][0]["metric_observed_at"]["engagements"], engine._iso(self.now - 200))
        self.assertEqual(result["posts"][0]["observed_at"], engine._iso(self.now))
        self.assertEqual(result["carried_coverage"]["profile_clicks"], 1)
        self.assertEqual(result["engagements"], 4)
        self.assertEqual(result["profile_clicks"], 0)
        self.assertEqual(result["impressions"], 30)

    def test_engagement_rates_require_paired_counts_and_weight_by_impressions(self):
        def sample(pid, offset, impressions, engagements):
            post = {"id": pid, "conversation_id": pid, "text": pid, "created_at": engine._iso(self.now-600),
                    "public_metrics": {"impression_count": impressions},
                    "non_public_metrics": {"engagements": engagements}}
            engine.save_own(self.path, post, self.now + offset)

        sample("1", -400, 0, 7)
        sample("2", -400, None, 9)
        sample("2", -300, 300, None)
        missing = engine.dashboard(self.path, self.now)["own"]
        self.assertTrue(all(p["engagement_rate"] is None for p in missing["posts"]))
        self.assertEqual(missing["engagement_rate"], {"ratio": None, "engagements": 0, "impressions": 0, "post_count": 0})

        sample("3", -300, 10, 8)
        sample("3", -200, 20, 22)
        sample("3", -100, 40, None)
        sample("3", 100, 60, 50)
        sample("4", -100, 200, 0)
        own = engine.dashboard(self.path, self.now)["own"]
        pairs = {p["id"]: p["engagement_rate"] for p in own["posts"]}
        self.assertEqual(pairs["3"], {"ratio": 1.1, "engagements": 22, "impressions": 20,
                                      "observed_at": engine._iso(self.now-200)})
        self.assertEqual(pairs["4"]["ratio"], 0)
        self.assertEqual(own["engagement_rate"], {"ratio": 0.1, "engagements": 22, "impressions": 220, "post_count": 2})

    def test_three_observations_compare_rates_across_unequal_intervals(self):
        def sample(offset, impressions, clicks=None):
            post = {"id": "1", "conversation_id":"1", "text":"test", "created_at":engine._iso(self.now-1000),
                    "public_metrics":{"impression_count":impressions}, "non_public_metrics":{"user_profile_clicks":clicks}}
            engine.save_own(self.path, post, self.now + offset)

        def current(offset):
            return engine.dashboard(self.path, self.now + offset)["own"]["posts"][0]

        sample(-600, 0, 3)
        sample(-540, None, 1)
        sample(-480, 20, 4)
        sample(-421, None, 99)
        sample(-420, 40)
        sample(-360, 60, 0)
        sample(-300, 60)
        self.assertNotIn("exposure_window", current(-540))
        self.assertIsNone(current(-540)["profile_click_rate"])
        self.assertIsNone(current(-421)["exposure_trend"])
        item = current(-420)
        trend = item["exposure_trend"]
        self.assertEqual(item["exposure_window"],trend["latest"])
        self.assertEqual(trend["direction"], "up")
        for key, start, end, before, after, rate in [("previous",-600,-480,0,20,10),
                                                    ("latest",-480,-420,20,40,20)]:
            self.assertEqual(trend[key], {"start":engine._iso(self.now+start), "end":engine._iso(self.now+end),
                                         "duration_seconds":end-start, "before":before, "after":after, "rate":rate})
        self.assertEqual(item["profile_click_rate"], {"per_thousand":200, "clicks":4, "impressions":20,
                                                    "observed_at":engine._iso(self.now-480)})
        self.assertEqual(current(-360)["exposure_trend"]["direction"], "flat")
        self.assertEqual(current(-300)["exposure_trend"]["direction"], "down")
        self.assertEqual(current(-300)["profile_click_rate"]["per_thousand"], 0)

    def test_archive_preserves_chronology_raw_missingness_and_posts_older_than_week(self):
        with sqlite3.connect(self.path) as db:
            for pid, kind, age in [("1","quote",2*engine.WEEK),("2","post",60),("3","reply",60),
                                   ("4","repost",60),("5",None,60),("6","post",-60)]:
                db.execute("INSERT INTO own_posts VALUES(?,?,?,?)",(pid,pid,self.now-age,kind))
            for offset, imp, eng in [(-120,10,2),(-60, None,12),(10,20,4)]:
                db.execute("INSERT INTO own_samples VALUES(?,?,?,?,?,?)",("1",self.now+offset,imp,eng,None,None))
        archive = engine.archived_own_posts(self.path, self.now)
        self.assertEqual([p["id"] for p in archive],["2","1"])
        self.assertEqual(archive[0]["samples"],[])
        self.assertIsNone(archive[0]["observed_at"])
        old = archive[1]
        self.assertEqual(old["post_type"],"quote")
        self.assertEqual([(s["observed_at"],s["impressions"],s["engagements"]) for s in old["samples"]],
                         [(engine._iso(self.now-120),10,2),(engine._iso(self.now-60),None,12)])
        self.assertIsNone(old["samples"][0]["profile_clicks"])
        self.assertEqual(old["impressions"],10)
        self.assertEqual(engine.dashboard(self.path,self.now)["own"]["post_count"],0)

    def test_own_reports_include_only_standalone_posts_and_quotes(self):
        cases = [
            ("post", {"conversation_id":"1"}, "@Lab 发布测试数据了"),
            ("quote", {"conversation_id":"2","referenced_tweets":[{"type":"quoted","id":"80"}]}, "我的看法"),
            ("reply", {"conversation_id":"80"}, "自己继续补充"),
            ("reply", {"in_reply_to_user_id":"42"}, "没有 @ 开头"),
            ("reply", {"referenced_tweets":[{"type":"quoted","id":"80"},{"type":"replied_to","id":"81"}]}, "回复时引用"),
            ("repost", {"conversation_id":"6","referenced_tweets":[{"type":"retweeted","id":"82"}]}, "单纯转发"),
            ("unknown", {}, "外观像原创"),
        ]
        for i,(kind,fields,text) in enumerate(cases,1):
            with self.subTest(kind=kind, fields=fields):
                post = dict(fields, id=str(i), text=text, created_at=engine._iso(self.now-500),
                            public_metrics={"impression_count":10*i},
                            non_public_metrics={"engagements":i,"url_link_clicks":i,"user_profile_clicks":i})
                self.assertEqual(engine.classify_own(post),kind)
                self.assertEqual(engine.save_own(self.path,post,self.now-400),kind in ("post","quote"))
        own = engine.dashboard(self.path,self.now)["own"]
        self.assertEqual({p["id"] for p in own["posts"]},{"1","2"})
        self.assertEqual((own["post_count"],own["impressions"],own["engagements"],
                          own["link_clicks"],own["profile_clicks"]),(2,30,3,3,3))
        self.assertEqual(set(own["coverage"].values()),{2})
        with sqlite3.connect(str(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM own_posts").fetchone(),(2,))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM own_samples").fetchone(),(2,))

    def test_legacy_records_quarantined_until_types_verified_without_mutating_counts(self):
        path = Path(self.tmp.name)/"legacy.sqlite"
        with sqlite3.connect(str(path)) as db:
            db.execute("CREATE TABLE own_posts(id TEXT PRIMARY KEY,text TEXT,created REAL)")
            db.executemany("INSERT INTO own_posts VALUES(?,?,?)",[(str(i),"内容",self.now-500) for i in range(3)])
        engine.init(path)
        with sqlite3.connect(str(path)) as db:
            db.executemany("INSERT INTO own_samples VALUES(?,?,?,?,?,?)",[(str(i),self.now-100,42,6,5,4) for i in range(3)])
        self.assertEqual(set(engine.pending_own_ids(path)),{"0","1","2"})
        self.assertEqual(engine.dashboard(path,self.now)["own"]["post_count"],0)
        self.assertEqual(engine.apply_own_types(path,{"0":"post","1":"reply","2":"unknown"}),2)
        engine.init(path)
        self.assertEqual(engine.apply_own_types(path,{"0":"post","1":"reply"}),0)
        self.assertEqual(engine.pending_own_ids(path),["2"])
        own = engine.dashboard(path,self.now)["own"]
        self.assertEqual([p["id"] for p in own["posts"]],["0"])
        self.assertEqual(own["impressions"],42)
        self.assertEqual(own["posts"][0]["observed_at"],engine._iso(self.now-100))
        with sqlite3.connect(str(path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM own_samples").fetchone(),(3,))

    def test_comparable_peers_use_only_24h_samples(self):
        self.post("a", self.now - 86401, "教程", {"impression_count": 1, "retweet_count": 0})
        self.post("b", self.now - 60, "科普", {"impression_count": 9000, "retweet_count": 900})
        before = engine.dashboard(self.path, self.now)["peers"][0]
        self.assertEqual(before["mature"], 0)
        self.assertIsNone(before["impressions"])
        self.assertIn("a", engine.due(self.path, self.now))
        engine.sample(self.path, "a", {"impression_count": 22, "retweet_count": 5}, self.now)
        row = engine.dashboard(self.path, self.now)["peers"][0]
        self.assertEqual((row["posts"], row["mature"], row["impressions"]), (2, 1, 22))
        self.assertIsNone(row["quotes"])

    def test_historical_peer_comparison(self):
        created = self.now - 86400
        self.post("known", created)
        self.post("pending", created)
        self.post("new", self.now)
        self.post("late", created, observed=self.now + 1)
        self.post("future", self.now + 1, observed=self.now)
        engine.sample(self.path, "known", {"impression_count": 20, "retweet_count": 0}, self.now)
        engine.sample(self.path, "pending", {"impression_count": 80, "quote_count": 1}, self.now + 1)

        at_cutoff = engine.dashboard(self.path, self.now)["peers"]
        self.assertEqual(at_cutoff, [{
            "handle": "Example", "category": "其他", "posts": 3, "mature": 1,
            "impressions": 20, "reposts": 0, "quotes": None,
            "coverage": {"impressions": 1, "reposts": 1, "quotes": 0},
        }])
        later = engine.dashboard(self.path, self.now + 1)["peers"][0]
        self.assertEqual((later["posts"], later["mature"], later["impressions"]), (5, 3, 50))

    def test_demo_isolated_idempotent(self):
        engine.seed_demo(self.path)
        first = engine.dashboard(self.path)
        engine.seed_demo(self.path)
        self.assertEqual(first, engine.dashboard(self.path))
        self.assertTrue(any(item["state"] == "hot" for item in first["signals"]))
        self.assertTrue(any(item["source_count"] > 1 for item in first["news"]))
        self.assertTrue(first["own"]["post_count"])
        self.assertTrue(any(item["mature"] for item in first["peers"]))
        second_path = Path(self.tmp.name) / "live.sqlite"
        engine.init(second_path)
        engine.save_followers(second_path, 100)
        with self.assertRaises(ValueError):
            engine.seed_demo(second_path)

    def test_completed_legacy_demo_keeps_its_six_known_originals(self):
        path = Path(self.tmp.name)/"old-demo.sqlite"
        with sqlite3.connect(str(path)) as db:
            db.execute("CREATE TABLE own_posts(id TEXT PRIMARY KEY,text TEXT,created REAL)")
            db.executemany("INSERT INTO own_posts VALUES(?,?,?)",[(str(940000+i),"演示",self.now) for i in range(6)])
            db.execute("CREATE TABLE engine_flags(key TEXT PRIMARY KEY,value TEXT NOT NULL)")
            db.executemany("INSERT INTO engine_flags VALUES(?,?)",[("demo_started",str(self.now)),("demo_complete","1")])
        engine.seed_demo(path)
        with sqlite3.connect(str(path)) as db:
            self.assertEqual(db.execute("SELECT post_type,count(*) FROM own_posts GROUP BY post_type").fetchall(),
                             [("post",6)])


if __name__ == "__main__":
    unittest.main()
