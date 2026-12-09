import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import engine
import growth_review as g
import series


class GrowthReviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Path(tmp.name)/"review.db"
        self.now=datetime(2026,12,5,20,tzinfo=g.CN).timestamp()
        engine.init(self.path)
        series.init(self.path)
        g.init(self.path)

    def post(self,pid,created,age=3600,views=100,eng=10,clicks=2,public=None,text="实测 DeepSeek V4"):
        raw=dict(id=pid,conversation_id=pid,created_at=created,text=text,
                 public_metrics={"impression_count":views,**(public or {})},
                 non_public_metrics={"engagements":eng,"user_profile_clicks":clicks})
        engine.save_own(self.path,raw,created+age)

    def test_comparison_as_of_weighting_zero_strict_threshold_and_coverage(self):
        for j in range(14):
            t=self.now-(j+.5)*g.DAY
            self.post(str(j),t,60,10000 if j>=7 else 11000,20,10,dict(like_count=5,bookmark_count=1,quote_count=0,retweet_count=2))
        self.post("0",self.now-.5*g.DAY,120,22000,None,None)
        self.post("8",self.now-8.5*g.DAY,8*g.DAY,90000,999,900)
        r=g.current(self.path,self.now)
        p=r["periods"]
        self.assertEqual(p["previous"]["median"],10000)
        self.assertEqual(p["current"]["viral"],1)
        self.assertIsNone(p["changes"]["viral"])
        self.assertAlmostEqual(p["changes"]["median"],.1)
        self.assertEqual(p["current"]["days"]["profile"],7)
        self.assertAlmostEqual(r["entities"]["DeepSeek"]["profile"],10/11000)
        self.assertEqual(r["meta"]["0"]["ratios"]["share_like"],.4)
        self.assertEqual(r["meta"]["0"]["ratios"]["profile_eng"],.5)
        with engine._db(self.path) as db:
            db.execute("DELETE FROM own_actions WHERE post='12'")
            db.execute("DELETE FROM own_samples WHERE post='12'")
        self.assertIsNone(g.current(self.path,self.now)["periods"]["changes"]["median"])

    def test_baseline_one_point_per_prior_post_and_no_future_leakage(self):
        for j in range(22):
            t=self.now-(23-j)*7200
            self.post(str(j),t,3600,j+10)
            self.post(str(j),t,4300,999999)
        r=g.current(self.path,self.now)
        self.assertEqual(r["age"][1]["n"],22)
        last=r["meta"]["21"]["signals"][-1]
        self.assertEqual((last["n"],last["p50"],last["views"],last["status"]),(21,20,31,"超过同期 P90"))
        self.assertEqual(r["meta"]["0"]["signals"][0]["n"],0)

    def test_rewrite_pool_persistence_same_age_follow_and_race(self):
        for j,v in enumerate((10,20,40,90,200)):
            t=self.now-(8+j/10)*g.DAY
            self.post(str(j),t,3600,v,9,3)
        self.post("new",self.now-g.DAY,3600,150,15,5)
        for j in range(4):
            self.post("benchmark"+str(j),self.now-2*g.DAY,6*3600,1000,10,0)
        self.assertEqual(g.current(self.path,self.now)["priority"],[])
        self.post("0",self.now-8*g.DAY,6*3600,200,20,3)
        r=g.current(self.path,self.now)
        self.assertEqual(r["pool"],5)
        self.assertEqual(r["priority"][0]["id"],"0")
        g.change(self.path,dict(action="queue",id="0",status="ignored"))
        self.assertNotIn("0",[r["id"] for r in g.current(self.path,self.now)["priority"]])
        with self.assertRaises(ValueError):
            g.change(self.path,dict(action="queue",id="0",status="rewritten",newer="0"))
        for k,n in (("0",2),("new",7)):
            g.change(self.path,dict(action="note",id=k,note="手工证据",tags="原作者引用",follows=n,follows_hours=1,base=None))
        with self.assertRaises(ValueError):
            g.change(self.path,dict(action="note",id="0",note="stale",base=None))
        g.change(self.path,dict(action="queue",id="0",status="rewritten",newer="new"))
        c=g.current(self.path,self.now)["queue"]["0"]["compare"]
        self.assertEqual((c["views"],c["follow_delta"]),([10,150],5))
        g.change(self.path,dict(action="note",id="new",note="different checkpoint",follows=8,follows_hours=12))
        self.assertIsNone(g.current(self.path,self.now)["queue"]["0"]["compare"]["follow_delta"])

    def test_local_news_anchor_and_confirm_series_atomically(self):
        t=self.now-2*g.DAY
        source=dict(id="99",text="release",created_at=t,author_id="src",public_metrics={})
        engine.ingest(self.path,source,dict(handle="src",name="Source",kind="official"),t)
        self.post("1",t+1800,text="实测 MiniMax M4 https://x.com/src/status/99")
        self.post("2",t+8000,text="实测 MiniMax M4")
        r=g.current(self.path,self.now)
        self.assertEqual(r["news"]["bands"][0]["posts"],1)
        g.change(self.path,dict(action="note",id="2",news="99"))
        self.assertEqual(g.current(self.path,self.now)["news"]["bands"][2]["posts"],1)
        choice=r["suggestions"][0]
        with self.assertRaises(ValueError):
            g.change(self.path,dict(action="confirm",name=choice["name"],ids=["1"]))
        g.change(self.path,dict(action="confirm",**choice))
        g.change(self.path,dict(action="confirm",**choice))
        r=g.current(self.path,self.now)
        self.assertEqual(r["curves"][choice["name"]]["1"],[100,100])
        self.assertEqual(len(r["suggestions"]),0)

    def test_report_date_boundary_no_future_measurement_and_immutable_archive(self):
        t=datetime(2026,12,4,23,0,tzinfo=g.CN).timestamp()
        self.post("1",t,300,30)
        self.post("1",t,3700,30000)
        self.post("2",t+4000,100,50)
        body=dict(end="2026-12-04")
        r=g.save_report(self.path,body,self.now)
        self.assertEqual(r["document"]["periods"]["current"]["median"],30)
        self.assertEqual(r["document"]["periods"]["current"]["posts"],1)
        self.assertEqual(len(r["document"]["strategies"]),3)
        self.assertEqual(g.save_report(self.path,body,self.now)["id"],r["id"])
        self.post("1",t,400,40)
        later=g.save_report(self.path,body,self.now)
        self.assertNotEqual(r["id"],later["id"])
        self.assertEqual(g.get_report(self.path,str(r["id"]))["document"]["periods"]["current"]["median"],30)
        with self.assertRaises(ValueError):
            g.save_report(self.path,dict(end="2026-12-06"),self.now)
