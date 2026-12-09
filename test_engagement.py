import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import account
import budget
import engine
import engagement
from local_settings import private_write


class GrowthTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.path=root/'test.db'
        engine.init(self.path)
        self.a=account.Account({"expected_user_id":"42","client_id":"app","owned_verified":True},self.path,root)
        private_write(self.a.record,dict(user_id="42",client_id="app",access="test",refresh="test",expires=time.time()+3600))
        self.root=dict(id="123",text="工具发布",author_id="42",conversation_id="123",created_at=engine._iso(time.time()-600),
                       public_metrics={"impression_count":100,"quote_count":2})
        engine.save_own(self.path,self.root)
        self.net=patch("account._request").start()
        self.addCleanup(patch.stopall)
        self.author=dict(id="88",name="Alpha",username="alpha",profile_image_url="https://pbs.twimg.com/test.jpg",
                         public_metrics={"followers_count":42000},verified_type="blue")
        self.response={"data":[dict(id="456",text="评论",author_id="88",conversation_id="123",
                              referenced_tweets=[dict(type="replied_to",id="123")],created_at=self.root["created_at"])],
                       "includes":{"users":[self.author]}}

    def test_mentions_budget_dedup_association_local_flags_and_manual_only(self):
        self.net.return_value=self.response
        self.a.engagement_state()
        self.net.assert_not_called()
        self.a.follow_up({"action":"mentions"})
        self.assertEqual(self.net.call_args.args[0],account.API+"/users/42/mentions")
        self.assertEqual(self.net.call_args.kwargs["params"]["max_results"],30)
        self.a.follow_up({"action":"mentions"})
        self.a.follow_up({"action":"handled","id":"456","value":True})
        self.a.follow_up({"action":"topic","id":"456","value":True})
        item=self.a.engagement_state()["items"][0]
        self.assertEqual((item["original"],item["followers"],item["done"],item["saved"]),("工具发布",42000,True,True))
        self.assertEqual(self.net.call_count,1)
        with engine._db(self.path) as db: db.execute("UPDATE engage_checks SET at=at-65")
        self.a.follow_up({"action":"mentions"})
        self.assertEqual(self.net.call_args.kwargs["params"]["since_id"],"456")
        self.assertEqual(budget.status(self.path)["used_mills"],11)

    def test_filtered_paid_queries_and_caches(self):
        for kind in ["analytics","quotes"]:
            with self.assertRaises(account.AccountError):
                self.a.follow_up({"action":kind,"id":"777"})
        self.net.assert_not_called()
        self.net.return_value=self.response
        self.a.follow_up(dict(action="quotes",id="123"))
        self.assertEqual(self.net.call_args.args[0],account.API+"/tweets/123/quote_tweets")
        self.assertEqual(self.net.call_args.kwargs["params"]["max_results"],20)
        self.net.return_value={"data":[{"id":"123","timestamped_metrics":[{"metrics":{
            "follows":0,"detail_expands":12,"impressions":150}}]}]}
        self.a.follow_up(dict(action="analytics",id="123"))
        params=self.net.call_args.kwargs["params"]
        self.assertEqual((params["ids"],params["granularity"]),("123","total"))
        d=self.a.engagement_state()["checks"]["analytics:123"]["data"]
        self.assertEqual((d["follows"],d["detail_expands"],d["impressions"]),(0,12,150))
        self.a.follow_up(dict(action="analytics",id="123"))
        self.a.follow_up(dict(action="quotes",id="123"))
        self.assertEqual(self.net.call_count,2)

    def test_denied_is_local_and_cached(self):
        for status in [401,403,404]:
            with self.subTest(status=status):
                with engine._db(self.path) as db: db.execute("DELETE FROM engage_checks")
                self.net.reset_mock()
                self.net.side_effect=account.XError(status)
                self.assertIn("暂未开放",self.a.follow_up(dict(action="analytics",id="123"))["message"])
                self.a.follow_up(dict(action="analytics",id="123"))
                self.assertEqual(self.net.call_count,1)
        self.assertEqual(budget.status(self.path)["used_mills"],0)

    def test_enrichment_preserves_zero_and_does_not_request_replies(self):
        p=dict(self.root,context_annotations=[{"domain":{"name":"AI"},"entity":{"name":"AI"}}],
               attachments={"media_keys":["v","p"]},note_tweet={"text":"完整全文"})
        self.net.return_value={"data":[p],"meta":{"result_count":1},"includes":{"media":[
            {"media_key":"v","type":"video","duration_ms":1500,"non_public_metrics":{"playback_0_count":10,"playback_100_count":0}},
            {"media_key":"p","type":"photo"}]}}
        self.a.sample_window(12)
        self.assertEqual(self.net.call_count,1)
        params=self.net.call_args.kwargs["params"]
        self.assertEqual(params["expansions"],"attachments.media_keys")
        self.assertIn("replies",params["exclude"])
        self.assertIn("organic_metrics",params["media.fields"])
        reply=dict(self.root,id="555",in_reply_to_user_id="42",referenced_tweets=[dict(id="123",type="replied_to")],
                   public_metrics={"impression_count":60})
        engine.save_own(self.path,reply)
        r=engine.archived_own_posts(self.path)[0]
        self.assertEqual(r["text"],"完整全文")
        self.assertEqual(r["depth"]["tags"],["AI"])
        self.assertEqual(r["depth"]["conversation_id"],"123")
        self.assertEqual(r["depth"]["videos"][0]["counts"],[10,None,None,None,0])
        self.assertEqual(r["continuation"]["views"],60)
        self.assertEqual(r["quote_count"],2)
