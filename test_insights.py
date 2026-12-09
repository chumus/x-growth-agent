import tempfile
import unittest
from pathlib import Path

import engine
import insights


class InsightsTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name)/"own.db"
        self.now = engine._ts("2026-12-05T12:00:00Z")
        engine.init(self.path)

    def post(self, pid, views, engagements=None, created=None, at=None, public=None, private=None):
        p = dict(id=pid,conversation_id=pid,text="试一下",created_at=created or self.now-3600,
                 public_metrics=dict(impression_count=views, **(public or {})),
                 non_public_metrics=dict(engagements=engagements, **(private or {})))
        engine.save_own(self.path,p,at if at is not None else self.now)

    def summary(self):
        return engine.dashboard(self.path,self.now)["own"]["insights"]

    def test_distribution_days_rates_and_quality_use_independent_denominators(self):
        for j, (v,e,b) in enumerate([(10,5,1),(20,1,0),(30,0,0),(1000,70,4)]):
            self.post(str(j),v,e,public={"bookmark_count":b})
        i = self.summary()
        self.assertEqual(insights.quantile([1,2,3,4],.75),3.25)
        self.assertEqual(i["median"],25)
        self.assertEqual(i["bins"],[3,1,0,0])
        self.assertAlmostEqual(i["top_share"],1000/1060)
        self.assertEqual(i["rate_coverage"],[4,4,0])
        self.assertEqual(i["actions"]["fields"][-1],{"count":5,"n":4,"share":None})
        self.assertEqual(i["per_post"]["0"]["reasons"],[])
        self.assertEqual(i["per_post"]["1"]["reasons"],[])
        self.assertEqual(i["per_post"]["0"]["actions"]["counts"],[None,None,None,None,1])
        self.assertIsNone(i["daily"]["changes"]["views"])
        self.assertEqual(sum(g["n"] for g in i["timing"]["hours"]),4)
        self.assertEqual(sum(g["posts"] for g in i["timing"]["gaps"]),3)

    def test_mature_pool_uses_paired_observations_and_strict_median(self):
        day = insights.DAY
        created = self.now-day
        def sample(pid, age, views, eng=None, clicks=None, born=created):
            self.post(pid,views,eng,created=born,at=born+age,private={"user_profile_clicks":clicks})
        for j in range(12):
            sample(str(j),day,1000,10,1)
        for pid in ("qualified","early","small","few","median"):
            sample(pid,60,50)
        sample("qualified",21600,200,20,3)
        sample("qualified",day,250)
        sample("early",21599,200,190,19)
        sample("early",day,225)
        sample("small",21600,199,100,10)
        sample("small",day,220)
        sample("few",day,200,19,2)
        sample("median",day,1000,1000,100)
        sample("single",day,200,200,20)
        sample("young",21600,200,200,20,born=created+1)
        sample("young",day-1,210,200,20,born=created+1)
        sample("accelerating",21600,200,190)
        sample("accelerating",21660,205,190)
        sample("accelerating",21720,220,190)
        for age,views in [(21600,200),(21660,210),(21720,212),(21780,230)]:
            sample("accelerating2",age,views,190)
        sample("below",21600,210,200,20)
        sample("below",day,199)
        i=self.summary()
        self.assertEqual(i["rewrite_pool"]["median"],1000)
        self.assertEqual(i["rewrite_pool"]["size"],20)
        reasons={pid:m["reasons"] for pid,m in i["per_post"].items() if m["reasons"]}
        self.assertEqual(set(reasons),{"qualified"})
        self.assertEqual({r["metric"]:r["value"] for r in reasons["qualified"]},{"互动率":.1,"千次曝光主页点击":15})
        self.assertEqual(i["per_post"]["accelerating2"]["stage"],"二次加速")

    def test_bookmarks_require_twenty_distinct_paired_posts_and_three_saves(self):
        born=self.now-2*insights.DAY
        def save(pid,views,count,at):
            self.post(pid,views,created=born,at=at,public={"bookmark_count":count})
        for j in range(17):
            save(str(j),1000,0,self.now)
        for pid,count in [("candidate",3),("one",1)]:
            save(pid,200,count,born+21600)
            save(pid,200,count,self.now)
        self.post("missing",1000,created=born)
        first=self.summary()
        self.assertEqual(first["rewrite_pool"]["coverage"]["bookmark"],19)
        self.assertFalse(any(p["reasons"] for p in first["per_post"].values()))
        save("missing",1000,0,self.now)
        second=self.summary()
        self.assertEqual(second["rewrite_pool"]["coverage"]["bookmark"],20)
        self.assertEqual(second["per_post"]["candidate"]["reasons"],[dict(metric="收藏率",value=.015,cutoff=0)])
        self.assertEqual(second["per_post"]["one"]["reasons"],[])

    def test_snapshot_shape_partial_export_and_age_limits(self):
        self.post("1",10,None,created=self.now-4501)
        with engine._db(self.path) as db:
            db.execute("INSERT INTO own_export_actions VALUES(?,?,?,?)",
                       ("1",self.now-20,0,1))
        i=self.summary()
        self.assertEqual(i["per_post"]["1"]["actions"]["source"],"export")
        self.assertEqual(i["rate_coverage"],[0,0,0])
        self.assertEqual(sum(g["n"] for g in i["timing"]["hours"]),0)
        self.assertIsNone(i["funnel"])
        self.assertIsNone(i["daily"]["days"][0]["views"])

    def test_funnel_uses_only_paired_in_interval_and_excludes_future_counts(self):
        start=self.now-7200
        engine.save_followers(self.path,10,start)
        engine.save_followers(self.path,14,self.now-600)
        self.post("1",50,created=start+30,at=start+360,private={"user_profile_clicks":2})
        self.post("2",100,created=start-60,at=start+20,private={"user_profile_clicks":5})
        self.post("2",160,created=start-60,at=start+800,private={"user_profile_clicks":7})
        self.post("2",200,created=start-60,at=self.now,private={"user_profile_clicks":10})
        self.post("3",80,created=start-60,at=start+20,private={"user_profile_clicks":8})
        f=self.summary()["funnel"]
        self.assertEqual((f["views"],f["clicks"],f["net"],f["n"]),(110,4,4,2))
        self.assertEqual([p["id"] for p in f["peak"]["posts"]],["1","2"])

    def test_external_urls_and_content_evidence(self):
        self.assertIsNone(insights.external_links("https://t.co/id",{}))
        self.assertEqual(insights.external_links("https://t.co/id",{"urls":[dict(url="https://t.co/id",expanded_url="https://github.com/a")]}),1)
        self.assertEqual(insights.external_links("https://t.co/id",{},["https://t.co/id"]),0)
        self.assertEqual(insights.external_links("https://x.com/a/status/1",{}),0)
        p=dict(text="我认为这个思路有用",post_type="post")
        forms=dict(insights.content_forms(p,None,None))
        self.assertEqual(forms["附件"],"附件未知")
        self.assertIn("短观点",forms["写法特征"])
        self.assertFalse(any("纯文字" in l for _,l in insights.content_forms(p,None,None)))

    def test_observed_trajectory_uses_time_and_negative_counts_are_corrections(self):
        def stage(values):
            rows=[dict(observed_at=engine._iso(self.now-600+i*60),impressions=v) for i,v in enumerate(values)]
            return insights.trajectory(rows,self.now-2*86400)["stage"]
        self.assertEqual(stage([10,20,21,35]),"二次加速")
        self.assertEqual(stage([10,11,11]),"长尾趋稳")
        self.assertEqual(stage([10,20,18]),"曝光读数回调")
        self.assertEqual(stage([10]),"仅一次读数")
