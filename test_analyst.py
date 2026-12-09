import io
import json
import tempfile
import unittest
from pathlib import Path
import sqlite3
from unittest.mock import patch

import analyst
import engine


class BriefChecks(unittest.TestCase):
    def test_amount_keeps_original_scale_and_evidence(self):
        original = "We are committing $100 million to the project."
        text, amounts = analyst.protect(original)
        result = analyst.validate(dict(summary="该项目获得 MONEY_1_END。",angle="资金如何安排？",evidence=text),text,amounts)
        self.assertIn("$100 million",result["summary"])
        self.assertEqual(result["evidence"],original)
        for bad in ["该项目获得 1000 万美元。","该项目获得 MONEY_1_END，合计 1000 万美元。","该项目获得资助。"]:
            with self.assertRaises(ValueError):
                analyst.validate(dict(summary=bad,angle="用途？",evidence=text),text,amounts)
        with self.assertRaises(ValueError):
            analyst.validate(dict(summary="MONEY_1_END",angle="用途？",evidence="unrelated quote"),text,amounts)

    def test_invalid_local_reply_leaves_the_original_available(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "events.db"
            engine.init(path)
            analyst.prepare(path)
            post = {"id": "42", "text": "The budget is $5 million.", "created_at": 1800000000}
            engine.ingest(path, post, {"handle": "Lab", "kind": "official"}, 1800000000)
            invalid = {"summary": "changed", "angle": "用途？", "evidence": "invented quotation"}
            reply = {"message": {"content": json.dumps(invalid)}}
            with patch("analyst.urllib.request.build_opener") as opener:
                opener.return_value.open.return_value = io.BytesIO(json.dumps(reply).encode())
                with self.assertRaises(RuntimeError):
                    analyst.generate(path, post, "local-model")
                req = opener.return_value.open.call_args.args[0]
                self.assertEqual(req.full_url, "http://127.0.0.1:11434/api/chat")
                self.assertEqual(json.loads(req.data)["model"], "local-model")
            self.assertEqual(analyst.read(path), {})
            self.assertEqual(engine.dashboard(path, 1800000000)["news"][0]["text"], post["text"])

    def test_legacy_brief_is_not_displayed_as_validated(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/"old.db"
            with sqlite3.connect(path) as db:
                db.execute("CREATE TABLE local_briefs(post_id TEXT PRIMARY KEY, model TEXT,summary TEXT,angle TEXT,generated_at TEXT)")
                db.execute("INSERT INTO local_briefs VALUES('1','old','wrong','q','today')")
            analyst.prepare(path)
            self.assertEqual(analyst.read(path),{})
