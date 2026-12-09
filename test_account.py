import base64
from datetime import datetime, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import stat
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from account import Account, AccountError, API, XError
import budget
import engine


class OwnerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name)
        self.db = self.path / "growth.db"
        self.cfg = {"client_id": "local-id", "redirect_uri": "http://127.0.0.1:8877/callback",
                    "own_limit": 10, "expected_user_id": "42", "owned_verified": True,
                    "cap_mills": 5000}
        engine.init(self.db)
        self.a = Account(self.cfg, self.db, self.path)
        network = patch("account._request")
        self.net = network.start()
        self.addCleanup(network.stop)
        self.net.side_effect = self.respond
        self.n = 3

    def respond(self, url, *, params=None, form=None, headers=None):
        if url == API + "/oauth2/token":
            return {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 7200}
        if url in (API + "/users/me", API + "/users/42"):
            return {"data": {"id": "42", "username": "owner", "public_metrics": {"followers_count": 321}}}
        if url == API + "/users/42/tweets":
            n = min(self.n, int(params["max_results"]))
            start = int(params.get("until_id", "100"))
            now = datetime.now(timezone.utc).isoformat()
            posts = []
            for i in range(1, n+1):
                post = {"id": str(start-i), "conversation_id": str(start-i),
                        "author_id": "42", "text": "demo", "created_at": now,
                        "public_metrics": {"impression_count": 12}}
                if "non_public_metrics" in params["tweet.fields"]:
                    post["non_public_metrics"] = {"engagements": 4, "user_profile_clicks": 1}
                posts.append(post)
            return {"data": posts, "meta": {"result_count": n, "next_token": "page" if n < self.n else None}}
        self.fail("unexpected URL " + url)

    def auth(self):
        params = parse_qs(urlsplit(self.a.begin()).query)
        self.a.callback(params["state"][0], "consent-code")
        return params

    def test_manual_followers_is_one_verified_profile_read(self):
        self.auth()
        before = budget.status(self.db)["used_mills"]
        self.net.reset_mock()
        result = self.a.sample_followers()
        self.assertEqual(result["followers"], 321)
        self.assertEqual(self.net.call_count, 1)
        self.assertEqual(budget.status(self.db)["used_mills"] - before, result["estimated_mills"])
        self.net.side_effect = lambda *args, **kwargs: {"data":{"id":"99","public_metrics":{"followers_count":500}}}
        with self.assertRaises(AccountError):
            self.a.sample_followers()
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("SELECT count FROM followers").fetchall(), [(321,)])

    def test_manual_sampling_above_local_cap_and_official_credit_snapshot(self):
        self.auth()
        self.cfg["cap_mills"] = 1
        balance={"data":{"total_balance": "8.54"}}
        def fake(url, **kwargs):
            if url.endswith("/usage/credits"):
                return balance
            if url.endswith("/users/42/tweets"):
                return {"data":[], "meta":{"result_count":0}}
            return self.respond(url, **kwargs)
        self.cfg["bearer"]="app-only"
        self.net.side_effect=fake
        self.assertTrue(self.a.sample_window(12)["complete"])
        self.assertEqual(self.a.sample_followers()["followers"],321)
        self.assertEqual(self.a.status()["official_balance"]["mills"],8540)
        balance.clear()
        self.assertIsNone(self.a._credit_balance())
        self.assertEqual(self.a.status()["official_balance"]["mills"],8540)

    def test_manual_windows_reuse_coverage_and_existing_text(self):
        self.auth()
        now = int(time.time()) - 30
        archive = {
            str(i): {"id": str(i), "conversation_id": str(i), "author_id": "42",
                     "created_at": engine._iso(now - age), "text": "short",
                     "note_tweet": {"text": "full " + str(i)},
                     "public_metrics": {"impression_count": 90}}
            for i, age in [(1, 3600), (2, 18 * 3600)]
        }
        engine.save_own(self.db, archive["1"], now - 100)
        windows, lookups = [], []
        def fake(url, *, params, headers):
            if url.endswith("/users/42/tweets"):
                left, right = (engine._ts(params[k]) for k in ("start_time", "end_time"))
                windows.append((left, right, params["tweet.fields"]))
                rows = [p for p in archive.values() if left <= engine._ts(p["created_at"]) < right]
                return {"data": rows, "meta": {"result_count": len(rows)}}
            self.assertEqual(url, API + "/tweets")
            lookups.append((params["ids"], params["tweet.fields"]))
            return {"data": [archive[k] for k in params["ids"].split(",")]}
        self.net.side_effect = fake
        with patch("account.time.time", return_value=now + 15):
            r = self.a.sample_window(12)
        self.assertEqual((r["new"], r["updated"]), (0, 1))
        self.assertIn("note_tweet", windows[0][2])
        self.assertIn("context_annotations",windows[0][2])
        self.assertEqual(lookups, [])
        with patch("account.time.time", return_value=now + 75):
            r = self.a.sample_window(24)
        self.assertEqual((r["new"], r["updated"]), (1, 1))
        self.assertEqual([(a,b) for a,b,_ in windows[1:]], [(now,now+60), (now+60-86400, now-43200)])
        self.assertEqual([ids for ids,_ in lookups], ["1"])
        self.assertIn("context_annotations",lookups[0][1])
        with patch("account.time.time", return_value=now + 135):
            self.a.sample_window(12)
        self.assertEqual(windows[-1][:2], (now+60,now+120))
        self.assertEqual(lookups[-1][0], "1")
        self.assertNotIn("non_public_metrics",lookups[-1][1])
        rows = engine.dashboard(self.db,now+200)["own"]["posts"]
        self.assertEqual(rows[0]["text"], "full 1")
        self.assertIn("exposure_window", rows[0])

    def test_custom_range_scans_recent_then_older_public_metrics(self):
        self.auth()
        calls=[]
        def fake(url, *, params, headers):
            calls.append(params)
            return {"data":[],"meta":{"result_count":0}}
        self.net.side_effect=fake
        self.assertTrue(self.a.sample_window(733)["complete"])
        self.assertEqual(len(calls),2)
        self.assertEqual(calls[0]["start_time"], calls[1]["end_time"])
        self.assertEqual(engine._ts(calls[0]["end_time"])-engine._ts(calls[1]["start_time"]),733*3600)
        self.assertIn("non_public_metrics", calls[0]["tweet.fields"])
        self.assertNotIn("non_public_metrics", calls[1]["tweet.fields"])

    def test_all_pages_and_receipt_are_scoped_to_this_click(self):
        self.auth()
        now = int(time.time()) - 1800
        archive = [{"id":str(i), "conversation_id":str(i), "author_id":"42", "created_at":engine._iso(now+i),
                    "text":str(i), "public_metrics":{"impression_count":20}} for i in range(9, 0, -1)]
        for p in archive[2:]:
            engine.save_own(self.db, p, now+20)

        def fake(url, *, params, headers):
            if url.endswith("/users/42/tweets"):
                self.assertEqual(params["max_results"], 100)
                if params.get("pagination_token")=="older":
                    return {"data":archive[5:], "meta":{"result_count":4}}
                return {"data":archive[:5], "meta":{"result_count":5,"next_token":"older"}}
            self.assertEqual(url, API+"/tweets")
            self.assertEqual(set(params["ids"].split(",")), {"8","9"})
            return {"data":archive[:2]}
        self.net.side_effect = fake
        with patch.object(self.a, "_credit_balance", side_effect=[5000, 4992]):
            r = self.a.sample_window(12)
        self.assertEqual((r["new"],r["updated"],r["estimated_mills"],r["pending_mills"]), (2,7,19,0))
        self.assertEqual(r["balance_drop_mills"], 8)
        self.assertEqual(self.a.status()["last_sample_receipt"],r)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(set(x[0] for x in db.execute("select post from own_samples where observed>?",(now+20,))),
                             {str(i) for i in range(1,10)})

    def test_full_window_and_archive_paginate_beyond_one_hundred(self):
        self.auth()
        now = int(time.time()) - 1000
        archive = [{"id": str(i), "conversation_id": str(i), "created_at": engine._iso(now+i),
                    "author_id": "42", "text": str(i), "public_metrics": {"impression_count": 17}}
                   for i in range(113, 0, -1)]
        def fake(url, *, params, headers):
            if url.endswith("/tweets") and "ids" in params:
                ids = set(params["ids"].split(","))
                self.assertLessEqual(len(ids), 100)
                return {"data": [p for p in archive if p["id"] in ids]}
            left, right = engine._ts(params["start_time"]), engine._ts(params["end_time"])
            matches = [p for p in archive if left <= engine._ts(p["created_at"]) < right]
            offset = int(params.get("pagination_token", 0))
            size = params["max_results"]
            self.assertTrue(5 <= size <= 100)
            rows = matches[offset:offset+size]
            meta = {"result_count": len(rows)}
            if offset + size < len(matches):
                meta["next_token"] = str(offset + size)
            return {"data": rows, "meta": meta}
        self.net.side_effect = fake
        r = self.a.sample_window(12)
        self.assertEqual((r["new"],r["updated"]),(113,0))
        self.net.reset_mock()
        for hours in [0,168,100]:
            prompt = self.a.sample_window(hours)
            self.assertEqual(prompt,{"confirmation_required":True,"hours":hours,"estimated_count":113})
        for hours in [-1, 1.5, True, None, "10"]:
            with self.assertRaises(AccountError):
                self.a.sample_window(hours)
        self.net.assert_not_called()
        result=self.a.sample_window(0,confirmed=True)
        self.assertEqual((result["hours"],result["new"],result["updated"]),(0,0,113))
        self.assertTrue(all("ids" in c.kwargs["params"] for c in self.net.call_args_list))
        self.assertEqual(self.a.sample_window(72)["updated"],113)
        self.net.side_effect=lambda url,params,headers: {"errors":[{"resource_id":pid} for pid in params["ids"].split(",")]}
        missing=self.a.sample_window(0,confirmed=True)
        self.assertEqual((missing["updated"],missing["unavailable"]),(0,113))

    def test_manual_window_does_not_commit_partial_pagination(self):
        self.auth()
        now = int(time.time()) - 3600
        p = {"id":"1", "conversation_id":"1", "author_id":"42", "created_at":engine._iso(now),
             "text":"original", "public_metrics":{"impression_count":10}}
        self.net.side_effect = [{"data":[p], "meta":{"result_count":1,"next_token":"again"}}, XError(429)]
        with self.assertRaises(XError):
            self.a.sample_window(12)
        with sqlite3.connect(self.db) as db:
            self.assertEqual(db.execute("select count(*) from own_posts").fetchone()[0], 0)
            self.assertIsNone(db.execute("select value from engine_flags where key='manual_window_v2:42'").fetchone())
        receipt = self.a.status()["last_sample_receipt"]
        self.assertFalse(receipt["complete"])
        self.assertEqual(receipt["estimated_mills"], 1)
        self.assertIsNone(receipt["balance_drop_mills"])
        with self.assertRaises(AccountError):
            self.a.sample_window(-1)

    def test_resume_capped_private_sync_after_additional_daily_room(self):
        self.auth()
        day = datetime.now(timezone.utc).date().isoformat()
        with sqlite3.connect(self.db) as db:
            db.execute("""INSERT INTO owner_days(day,used,followers,complete,mode,capped)
                          VALUES(?,10,321,?,'private',1)""", (day, day))
        self.cfg["originals_fill_day"] = day
        self.a.sync()
        self.assertEqual(engine.dashboard(self.db)["own"]["coverage"]["engagements"], 3)
        calls = self.net.call_count
        self.a.sync()
        self.assertEqual(self.net.call_count, calls)

    def test_pkce_public_and_replay(self):
        self.assertEqual(self.a.status()["mode"], "unavailable")
        query = self.auth()
        self.assertEqual("tweet.read users.read offline.access", query["scope"][0])
        self.assertEqual(["S256"], query["code_challenge_method"])
        token_call = self.net.call_args_list[0].kwargs
        ver = token_call["form"]["code_verifier"]
        digest = base64.urlsafe_b64encode(sha256(ver.encode()).digest()).decode().rstrip("=")
        self.assertEqual([digest], query["code_challenge"])
        self.assertEqual("local-id", token_call["form"]["client_id"])
        self.assertNotIn("Authorization", token_call["headers"])
        self.assertEqual(0o600, stat.S_IMODE(self.a.record.stat().st_mode))
        self.assertTrue(self.a.status()["authorized"])
        self.assertNotIn("new-access", json.dumps(self.a.status()))
        self.assertEqual(10, budget.status(self.db)["used_mills"])
        with self.assertRaises(AccountError):
            self.a.callback(query["state"][0], "reuse")
        self.assertEqual(2, self.net.call_count)

    def test_confidential_basic_and_account_mismatch_preserve_binding(self):
        self.cfg["client_secret"] = "private"
        self.auth()
        expected = base64.b64encode(b"local-id:private").decode()
        self.assertEqual("Basic "+expected, self.net.call_args_list[0].kwargs["headers"]["Authorization"])
        original = self.a.record.read_bytes()
        self.net.side_effect = [self.respond(API + "/oauth2/token"), {"data": {"id": "7"}}]
        query = parse_qs(urlsplit(self.a.begin()).query)
        with self.assertRaises(AccountError):
            self.a.callback(query["state"][0], "other")
        self.assertEqual(original, self.a.record.read_bytes())

    def test_bad_state_and_cancel_make_no_request(self):
        query = parse_qs(urlsplit(self.a.begin()).query)
        with self.assertRaises(AccountError):
            self.a.callback("bad", "authorization")
        with self.assertRaises(AccountError):
            self.a.callback(query["state"][0], "")
        self.net.assert_not_called()
        with self.assertRaises(AccountError):
            self.a.callback(query["state"][0], "reuse")

    def test_public_snapshot_upgrades_to_private_same_day(self):
        self.cfg["bearer"] = "app-only"
        public = self.a.sync()
        self.assertEqual(("public", 321, 3), (public["mode"], public["followers"], public["posts"]))
        self.assertEqual(25, budget.status(self.db)["used_mills"])
        self.assertEqual("public", self.a.status()["mode"])
        requests = self.net.call_count
        self.assertEqual(public, self.a.sync())
        self.assertEqual(requests, self.net.call_count)
        with sqlite3.connect(self.db) as db:
            self.assertEqual([(None,)], db.execute("SELECT DISTINCT engagements FROM own_samples").fetchall())
        self.auth()
        private = self.a.sync()
        self.assertEqual("private", private["mode"])
        self.assertEqual(38, budget.status(self.db)["used_mills"])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(3, db.execute("SELECT count(*) FROM own_samples WHERE engagements=4").fetchone()[0])
        self.assertEqual(private, Account(self.cfg, self.db, self.path).sync())

    def test_ambiguous_timeline_failure_keeps_daily_and_monthly_reservations(self):
        self.auth()
        self.net.side_effect = [self.respond(API + "/users/me"), AccountError("连接中断。")]
        with self.assertRaises(AccountError):
            self.a.sync()
        self.assertEqual(5, self.a.status()["used"])
        self.assertEqual(5, budget.status(self.db)["pending_mills"])
        self.net.side_effect = self.respond
        self.assertEqual(3, self.a.sync()["posts"])

    def test_cap_rejects_before_post_request_and_preserves_daily_quota(self):
        self.cfg.update(bearer="app-only", cap_mills=11)
        with self.assertRaises(AccountError):
            self.a.sync()
        self.assertEqual(0, self.a.status()["used"])
        self.assertEqual(1, self.net.call_count)
        self.assertEqual(10, budget.status(self.db)["used_mills"])

    def test_refresh_is_rotated_and_invalid_grant_requests_reauth(self):
        self.auth()
        token = self.a._load()
        token["expires"] = time.time() - 30
        self.a.record.write_text(json.dumps(token))
        self.net.reset_mock()
        self.net.side_effect = [{"access_token":"rotated", "refresh_token":"replacement", "expires_in":3600},
                                self.respond(API + "/users/me"), {"meta":{"result_count":0}}]
        self.a.sync()
        self.assertEqual("replacement", self.a._load()["refresh"])
        self.assertEqual("Bearer rotated", self.net.call_args_list[1].kwargs["headers"]["Authorization"])
        token = self.a._load()
        token["expires"] = 0
        self.net.side_effect = XError(400)
        with self.assertRaisesRegex(AccountError, "重新授权"):
            self.a._access(token)
        self.assertFalse(self.a.status()["authorized"])

    def test_revoked_private_token_falls_back_without_spending_on_rejected_request(self):
        self.cfg["bearer"] = "app"
        self.auth()
        self.net.side_effect = XError(401)
        with self.assertRaises(AccountError):
            self.a.sync()
        self.assertEqual(10, budget.status(self.db)["used_mills"])
        self.assertEqual("public", self.a.status()["mode"])
        self.net.side_effect = self.respond
        self.assertEqual("public", self.a.sync()["mode"])

    def test_fill_legacy_reply_day_once_with_originals_within_upgrade_allowance(self):
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        self.cfg.update(bearer="app",own_limit=10, originals_fill_day=day)
        self.assertEqual(10, self.a._daily_limit("2099-12-31"))
        self.assertEqual(15, self.a._daily_limit(day))
        with sqlite3.connect(self.db) as conn:
            # This row predates relationship metadata. Keep it to support later verification.
            conn.execute("INSERT INTO own_posts(id,text,created) VALUES('1','prior reply',?)", (now.timestamp(),))
            conn.execute("INSERT INTO owner_days(day,used,saved,followers,head_done,mode,complete) "
                         "VALUES(?,5,5,321,1,'public',?)", (day,now.isoformat()))
        self.n=9
        result=self.a.sync_originals()
        self.assertEqual((5,False),(result["posts"],result["cached"]))
        self.assertEqual("retweets,replies",self.net.call_args.kwargs["params"]["exclude"])
        self.assertEqual("5",self.net.call_args.kwargs["params"]["max_results"])
        self.assertIn("note_tweet",self.net.call_args.kwargs["params"]["tweet.fields"])
        fields = set(self.net.call_args.kwargs["params"]["tweet.fields"].split(","))
        self.assertTrue({"referenced_tweets", "in_reply_to_user_id", "conversation_id"} <= fields)
        self.assertEqual(10,self.a.status()["used"])
        self.assertEqual(25,budget.status(self.db)["used_mills"])
        cached = Account(self.cfg,self.db,self.path).sync_originals()
        self.assertTrue(cached["cached"])
        self.assertEqual(0, cached["posts"])
        self.assertEqual(1,self.net.call_count)
        with sqlite3.connect(self.db) as conn:
            self.assertEqual("prior reply",conn.execute("SELECT text FROM own_posts WHERE id='1'").fetchone()[0])
        self.auth()
        self.assertEqual("private",self.a.sync()["mode"])
        self.assertEqual(15,self.a.status()["used"])

    def test_no_room_for_originals_while_five_private_slots_reserved(self):
        self.cfg.update(bearer="app",own_limit=10)
        with sqlite3.connect(self.db) as conn:
            conn.execute("INSERT INTO owner_days(day,used) VALUES(?,5)", (datetime.now(timezone.utc).date().isoformat(),))
        with self.assertRaisesRegex(AccountError,"额度"):
            self.a.sync_originals()
        self.net.assert_not_called()

    def test_fresh_regular_sync_already_covers_originals(self):
        self.cfg["bearer"]="app"
        self.a.sync()
        self.assertEqual("retweets,replies",self.net.call_args.kwargs["params"]["exclude"])
        self.net.reset_mock()
        self.assertTrue(self.a.sync_originals()["cached"])
        self.net.assert_not_called()

    def test_respects_pagination_limit_and_prevents_cross_process_duplicate(self):
        self.auth()
        self.n = 20
        result = self.a.sync()
        self.assertTrue(result["capped"])
        self.assertEqual(10, result["posts"])
        params = self.net.call_args_list[-1].kwargs["params"]
        self.assertEqual("95", params["until_id"])
        self.assertIn("non_public_metrics", params["tweet.fields"])
        another = Account(self.cfg, self.db, self.path)
        with self.a._operation(), self.assertRaisesRegex(AccountError, "正在进行"):
            another.sync()
        self.assertEqual(30, budget.status(self.db)["used_mills"])

    def test_entire_reply_page_advances_and_bills_all_resources(self):
        self.auth()
        self.n = 20
        def reply_pages(url, **kwargs):
            response = self.respond(url, **kwargs)
            if url != API + "/users/42/tweets":
                return response
            posts = response["data"]
            for post in posts:
                post["conversation_id"] = "17"
                post["in_reply_to_user_id"] = "42"
                post["referenced_tweets"] = [{"id": "17", "type": "replied_to"}]
            if kwargs["params"].get("until_id") == "95":
                posts[0].update(conversation_id=posts[0]["id"], text="@another 工具更新了")
                del posts[0]["in_reply_to_user_id"], posts[0]["referenced_tweets"]
                posts[1].update(conversation_id=posts[1]["id"],
                                referenced_tweets=[{"id":"7", "type":"quoted"}])
                del posts[1]["in_reply_to_user_id"]
                posts[2]["referenced_tweets"].append({"id":"7", "type":"quoted"})
                posts[3].update(conversation_id=posts[3]["id"],
                                referenced_tweets=[{"id":"7","type":"retweeted"}])
                del posts[3]["in_reply_to_user_id"]
            return response
        self.net.side_effect = reply_pages
        summary = self.a.sync()
        self.assertEqual(2, summary["posts"])
        self.assertEqual(10, self.a.status()["used"])
        self.assertEqual("95", self.net.call_args_list[-1].kwargs["params"]["until_id"])
        with sqlite3.connect(self.db) as db:
            self.assertEqual(["93","94"], [r[0] for r in db.execute("SELECT id FROM own_posts ORDER BY id")])
            self.assertEqual((2,10), db.execute("SELECT saved,used FROM owner_days").fetchone())
            db.execute("UPDATE owner_days SET saved=100")  # legacy counter mixed posts and replies
        self.net.reset_mock()
        self.assertEqual(summary, self.a.sync())
        self.net.assert_not_called()
        self.assertEqual(30, budget.status(self.db)["used_mills"])


if __name__ == "__main__":
    unittest.main()
