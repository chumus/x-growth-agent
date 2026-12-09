import io
import tempfile
from urllib.error import HTTPError
import unittest
from pathlib import Path
from unittest.mock import patch

import account
import budget
import engine
import radar


class RadarTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.path=root/"live"
        engine.init(self.path)
        self.owner=account.Account({"bearer":"test","expected_user_id":"42"},self.path,root)
        self.transport=patch("account._request").start()
        self.addCleanup(patch.stopall)
        self.now=1800001020
        patch("time.time",return_value=self.now).start()
        self.sleep=patch("radar.time.sleep").start()

    def call(self,action,**options):
        return radar.run(self.owner,dict(action=action,**options))

    def test_configuration_and_browsing_free(self):
        before=radar.state(self.path)["config"]
        self.assertEqual(len(before["sources"]),20)
        self.call("configure",key="terms",rows=["AI"],previous=radar.TERMS)
        with self.assertRaises(ValueError): self.call("scan",terms=radar.TERMS)
        with self.assertRaises(ValueError): self.call("configure",key="terms",rows=[],previous=radar.TERMS)
        self.call("configure",key="sources",rows=[],previous=before["sources"])
        with self.assertRaises(ValueError): self.call("catch")
        self.transport.assert_not_called()
        self.assertEqual(budget.status(self.path)["used_mills"],0)

    def test_rolling_baseline_idempotency_and_partial_scan(self):
        end=(self.now-15)//60*60
        response={"data":[dict(start=engine._iso(end-i*3600),end=engine._iso(end-i*3600+60),tweet_count=30 if i==1 else 10)
                          for i in range(1,26)],"meta":{"total_tweet_count":270}}
        terms=["AI","GPT"]
        self.call("configure",key="terms",rows=terms,previous=radar.TERMS)
        self.transport.side_effect=[response,account.XError(429),response]
        first=self.call("scan",terms=terms)
        self.assertEqual(first["succeeded"],["AI"])
        self.assertEqual(first["failed"][0]["status"],429)
        self.assertEqual(first["cost"],.005)
        second=self.call("scan",terms=terms)
        self.assertEqual(second["cached"],["AI"])
        self.assertEqual(second["succeeded"],terms)
        self.assertEqual(second["cost"],.005)
        reused=self.call("scan",terms=terms)
        self.assertEqual((reused["cost"],reused["failed"],reused["cached"]),(0,[],terms))
        results=radar.state(self.path)["results"]
        self.assertEqual((results["count:AI"]["ratio"],len(results["count:GPT"]["trend"])),(3,24))
        self.assertEqual(self.transport.call_count,3)
        self.assertEqual(budget.status(self.path)["used_mills"],10)
        self.assertIsNone(radar.volume({"data":[],"meta":{"total_tweet_count":0}},end)["ratio"])
        with self.assertRaises(ValueError): radar.volume(dict(response,meta={"total_tweet_count":99}),end)

    def test_all_eight_attempted_even_after_timeout_denial_and_malformed_response(self):
        zero={"data":[],"meta":{"total_tweet_count":0}}
        self.transport.side_effect=[zero]*4+[account.AccountError("连接 X 超时"),account.XError(429,"Too many requests"),
                                            {"data":[{}],"meta":{"total_tweet_count":5}},zero]
        summary=self.call("scan",terms=radar.TERMS)
        self.assertEqual([c.kwargs["params"]["query"] for c in self.transport.call_args_list],
                         ["("+term+")" for term in radar.TERMS])
        self.assertEqual(self.sleep.call_count,7)
        self.assertTrue(all(c.args==(.3,) for c in self.sleep.call_args_list))
        self.assertEqual(summary["succeeded"],radar.TERMS[:4]+["Cursor"])
        self.assertEqual(summary["empty"],summary["succeeded"])
        self.assertEqual([f["term"] for f in summary["failed"]],radar.TERMS[4:7])
        self.assertEqual(summary["failed"][1]["detail"],"Too many requests")
        self.assertEqual((summary["cost"],summary["pending_cost"]),(.030,.005))
        self.assertEqual(radar.state(self.path)["results"]["scan"],summary)

    def test_origin_uses_the_best_measured_post_only_if_none_qualifies(self):
        def fetch(metrics):
            self.transport.return_value={"data":[dict(id=str(i+1),text="a",author_id="9",created_at=engine._iso(self.now-30),
                        public_metrics={"like_count":n,"reply_count":0,"retweet_count":0} if n is not None else {})
                        for i,n in enumerate(metrics)]}
            with engine._db(self.path) as db: db.execute("DELETE FROM engine_flags WHERE key='radar/origin:Qwen'")
            return self.call("origin",term="Qwen")["result"]
        batch=fetch([1,0,8,None])
        self.assertEqual(([r["total"] for r in batch["posts"]],batch["received"]),([8],4))
        self.assertIn("最高互动样本",batch["warning"])
        self.assertEqual(self.call("origin",term="Qwen")["result"],batch)
        self.assertEqual(self.transport.call_count,1)
        self.assertEqual([r["total"] for r in fetch([0,11,12,3])["posts"]],[12,11])
        self.assertEqual(fetch([None,0])["posts"][0]["total"],0)
        self.assertIn("缺少完整互动数",fetch([None])["warning"])
        self.assertEqual(fetch([])["received"],0)

    def test_catcher_bounds_search_profiles_and_dedup(self):
        posts=[dict(id=str(100+i),author_id=str(i),text="new",created_at=engine._iso(self.now-120),
                    public_metrics=dict(like_count=20+i,retweet_count=2,reply_count=4)) for i in range(8)]
        users=[dict(id=str(i),username="ai"+str(i),public_metrics={"followers_count":200000}) for i in range(4,8)]
        self.transport.side_effect=[{"data":posts},{"data":users},{"data":posts,"includes":{"users":users}}]
        self.call("catch",minutes=120)
        self.call("catch",minutes=120)
        search,profiles=self.transport.call_args_list
        self.assertEqual(search.kwargs["params"]["max_results"],10)
        self.assertEqual(len(profiles.kwargs["params"]["ids"].split(",")),4)
        self.assertIn("lang:en",search.kwargs["params"]["query"])
        self.assertEqual(budget.status(self.path)["used_mills"],80)
        rows=radar.state(self.path)["results"]["catch:120"]["posts"]
        self.assertEqual(rows[0]["rate"],16.5)
        self.assertEqual(rows[0]["profile"]["followers"],200000)
        self.call("catch",minutes=30,full=True)
        self.assertEqual(self.transport.call_args.kwargs["params"]["max_results"],20)
        self.assertEqual(budget.status(self.path)["used_mills"],80)

    def test_keyword_search_and_unknown_transport_cost(self):
        self.transport.return_value={"data":[],"meta":{"result_count":0}}
        self.call("origin",term="Cursor",full=True)
        params=self.transport.call_args.kwargs["params"]
        self.assertEqual(engine._ts(params["end_time"])-engine._ts(params["start_time"]),1800)
        self.assertNotIn("expansions",params)
        self.transport.side_effect=account.AccountError("unconfirmed")
        with self.assertRaises(account.AccountError): self.call("origin",term="Gemini")
        self.assertEqual(budget.status(self.path)["pending_mills"],50)

    def test_news_success_and_denial_cache(self):
        self.transport.return_value={"data":[{"name":"AI","updated_at":engine._iso(self.now),"keywords":{"entities":[{"name":"OpenAI"}]}}]}
        self.call("stories")
        state=radar.state(self.path)["results"]["stories"]
        self.assertEqual(state["stories"][0]["tags"],["OpenAI"])
        self.assertEqual(self.transport.call_args.kwargs["params"]["max_age_hours"],24)
        with patch("time.time",return_value=self.now+100):
            self.transport.side_effect=account.XError(403)
            self.call("stories")
            self.call("stories")
        self.assertEqual(self.transport.call_count,2)
        self.assertEqual(radar.state(self.path)["results"]["stories"]["stories"],state["stories"])

class CountHTTPDiagnostics(unittest.TestCase):
    def test_retains_only_x_error_detail_on_count_requests(self):
        url=account.API+"/tweets/counts/recent"
        payload=b'{"errors":[{"detail":"Rate limit exceeded"}],"secret":"must not be stored"}'
        with patch("account.request.build_opener") as opener:
            opener.return_value.open.side_effect=HTTPError(url,429,"rate limited",{},io.BytesIO(payload))
            with self.assertRaises(account.XError) as ctx:
                account._request(url, params={"query":"Qwen"})
            self.assertEqual((ctx.exception.status,ctx.exception.detail),(429,"Rate limit exceeded"))
