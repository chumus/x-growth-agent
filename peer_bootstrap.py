"""One manual, bounded recent-search window per configured peer, for day-one comparisons."""
import contextlib
import sqlite3
import time
import urllib.error

import budget
import engine
from collector import CollectionError, Collector, POST_FIELDS


def _change(db_path, handle, state, saved=0, retry_at=0):
    with contextlib.closing(sqlite3.connect(str(db_path), timeout=15)) as db, db:
        db.execute("""INSERT INTO peer_bootstrap(handle,state,saved,retry_at) VALUES(?,?,?,?)
                      ON CONFLICT(handle) DO UPDATE SET state=excluded.state,saved=excluded.saved,
                      retry_at=excluded.retry_at""", (handle, state, saved, retry_at))


def bootstrap(db_path, config):
    """Make at most three ten-result queries; successful (including empty) windows never repeat."""
    engine.init(db_path)
    with contextlib.closing(sqlite3.connect(str(db_path), timeout=15)) as db, db:
        db.execute("""CREATE TABLE IF NOT EXISTS peer_bootstrap(
            handle TEXT PRIMARY KEY, state TEXT NOT NULL, saved INTEGER NOT NULL, retry_at REAL NOT NULL)""")
    result = {"state": "complete", "attempted": 0, "saved": 0, "peers": [], "message": ""}
    if not config.get("bearer"):
        return dict(result, state="paused", message="需要应用 Bearer 才能采集同行对照")
    if int(config.get("daily_limit", 25)) < 10:
        return dict(result, state="paused", message="同行补采每次查询需预留 10 条公开读取额度")
    # Bootstrap always performs bounded search, including when the ongoing collector uses a stream.
    client = Collector(dict(config, mode="poll"), db_path)
    peers = [(h, s) for h, s in client.sources.items() if s["kind"] == "peer"][:3]
    for handle, source in peers:
        try:
            with client.public_reads():
                with contextlib.closing(sqlite3.connect(str(db_path), timeout=15)) as db:
                    row = db.execute("SELECT state,saved,retry_at FROM peer_bootstrap WHERE handle=?", (handle,)).fetchone()
                now = time.time()
                if row and (row[0] == "done" or row[2] > now):
                    result["peers"].append({"handle": handle, "state": row[0], "saved": row[1],
                                            "retry_at": engine._iso(row[2]) if row[2] > now else None})
                    if row[0] != "done":
                        result.update(state="paused", message="上一请求仍在等待冷却，请稍后再试")
                        break
                    continue
                if client._usage() + 10 > client.limit:
                    result.update(state="paused", message="当日剩余额度不足 10 条，下一个 UTC 日可继续")
                    break
                # Leave 90 s at the oldest edge for network delay. Check exact post age again after receipt.
                params = {"query": "from:{} -is:retweet -is:reply".format(handle),
                          "start_time": engine._iso(now - 26 * 3600 + 90),
                          "end_time": engine._iso(now - 24 * 3600),
                          "max_results": 10, "sort_order": "recency", "tweet.fields": POST_FIELDS}
                _change(db_path, handle, "pending", retry_at=now + 300)
                result["attempted"] += 1
                payload = client._counted_posts("tweets/search/recent", params, 10, "同行 24 小时样本")
                posts = payload.get("data") or []
                client._admit([str(p["id"]) for p in posts])
                observed = time.time()
                saved = 0
                for post in posts:
                    if 86400 <= observed - engine._ts(post["created_at"]) <= 93600:
                        engine.ingest(db_path, post, source, observed_at=observed)
                        saved += 1
                _change(db_path, handle, "done", saved=saved)
                result["saved"] += saved
                result["peers"].append({"handle": handle, "state": "done", "saved": saved})
        except budget.BudgetError as exc:
            _change(db_path, handle, "waiting", retry_at=time.time() + 300)
            result.update(state="paused", message=str(exc))
            break
        except (CollectionError, urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
            wait = max(300, getattr(exc, "retry", None) or 0)
            retry_at = time.time() + wait
            _change(db_path, handle, "waiting", retry_at=retry_at)
            detail = str(exc) if isinstance(exc, CollectionError) else "同行补采响应中断或字段无效"
            result.update(state="paused", message="{}；{} 后可再次尝试".format(detail, engine._iso(retry_at)))
            result["peers"].append({"handle": handle, "state": "waiting", "saved": 0,
                                    "retry_at": engine._iso(retry_at)})
            break
    if not result["message"]:
        result["message"] = "已检查指定同行；单个时段没有符合条件的帖子时保留空白" if peers else "尚未配置同行信源"
    return result
