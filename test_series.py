from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest

import engine
import series


class SeriesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "archive.sqlite3"
        engine.init(self.db)
        series.init(self.db)
        self.start = datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp()

    def make_post(self, ident, hours, impressions, engagements=None, kind="post"):
        with engine._db(self.db) as db:
            db.execute("INSERT OR IGNORE INTO own_posts VALUES(?,?,?,?)",
                       (ident, "正文 " + ident, self.start, kind))
            db.execute("INSERT INTO own_samples(post,observed,impressions,engagements) VALUES(?,?,?,?)",
                       (ident, self.start + 3600*hours, impressions, engagements))

    def edit(self, pid, tag, action="add"):
        return series.change(self.db, {"post_id":pid, "tag":tag, "action":action})

    def test_add_remove_is_idempotent_and_persists(self):
        self.make_post("1", 6, 10)
        self.assertEqual(self.edit("1", "  实测  ")["tags"], ["实测"])
        self.edit("1", "实测")
        self.edit("1", "<开源>")
        series.init(self.db)
        state = series.read(self.db)
        self.assertEqual(state["memberships"], {"1":["<开源>", "实测"]})
        self.assertEqual(len(state["groups"]), 2)
        self.edit("1", "实测", "remove")
        self.edit("1", "实测", "remove")
        self.assertEqual(series.read(self.db)["memberships"], {"1":["<开源>"]})

    def test_counts_per_post_not_per_snapshot_and_paired_rates(self):
        self.make_post("1", 23, 100, 20)
        self.make_post("1", 24.5, 130)
        self.make_post("1", 25, 200, 90)
        self.make_post("1", 40, 9000, 4000)
        self.make_post("2", 24, 50, 0, "quote")
        self.make_post("3", 24, 0, 8)
        self.make_post("4", 100, 430)
        for p in "1234":
            self.edit(p, "A")
        g, = series.read(self.db)["groups"]
        self.assertEqual(len(g["posts"]), 4)
        self.assertEqual(g["by_age"]["24"], {
            "exposure_count":3, "median_impressions":50,
            "rate_count":2, "median_rate":0.10,
        })
        self.assertEqual(g["by_age"]["1"], {
            "exposure_count":0, "median_impressions":None, "rate_count":0, "median_rate":None,
        })
        self.assertEqual(g["by_age"]["96"]["median_impressions"], 430)

    def test_reject_replies_missing_posts_and_invalid_labels(self):
        self.make_post("1", 1, 0, kind="reply")
        self.make_post("2", 1, 0)
        for p, tag, op in [("1","test","add"),("unknown","test","add"),("2","  ","add"),
                           ("2","x"*65,"add"),("2","abc\ndef","add"),("2","abc","drop")]:
            with self.subTest(p=p, tag=tag, op=op), self.assertRaises(ValueError):
                self.edit(p, tag, op)
        self.assertEqual(series.read(self.db)["groups"], [])
