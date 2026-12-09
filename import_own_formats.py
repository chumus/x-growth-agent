"""Supplement existing own posts from the connected account's local X data export."""
import argparse
import json
from email.utils import parsedate_to_datetime
from pathlib import Path

import engagement
import engine
import insights


def read_export(file):
    return json.loads(file.read_text().split("=", 1)[1].rstrip(" ;\r\n"))


def import_archive(path, directory, user_id):
    account = read_export(directory/"account.js")[0]["account"]
    if not user_id or str(account["accountId"]) != str(user_id):
        raise ValueError("导出文件与看板账号不一致")
    at = insights.ts(read_export(directory/"manifest.js")["archiveInfo"]["generationDate"])
    files = sorted(directory.glob("tweets-part*.js")) + [directory/"tweets.js"]
    engine.init(path)
    count = 0
    with engine._db(path) as db:
        known = dict(db.execute("SELECT id,text FROM own_posts WHERE post_type IN ('post','quote')"))
        for file in files:
            for item in read_export(file):
                post = item["tweet"]
                pid = post["id_str"]
                parent=post.get("in_reply_to_status_id_str")
                if parent in known and str(post.get("in_reply_to_user_id_str"))==str(user_id):
                    # A direct self-reply to a verified root is the second post of a thread.
                    observed=db.execute("""SELECT impressions,observed FROM own_samples WHERE post=?
                        AND impressions IS NOT NULL ORDER BY observed DESC LIMIT 1""",(pid,)).fetchone()
                    views=observed[0] if observed else post.get("public_metrics",{}).get("impression_count")
                    engagement.continuation(db,dict(id=pid,author_id=user_id,in_reply_to_user_id=user_id,
                        conversation_id=parent,referenced_tweets=[{"type":"replied_to","id":parent}],
                        created_at=parsedate_to_datetime(post["created_at"]).isoformat(),
                        public_metrics={"impression_count":views}),user_id,observed[1] if observed else at)
                if pid not in known:
                    continue
                entities = post.get("entities") or {}
                media = (post.get("extended_entities") or entities).get("media", [])
                kinds = {m.get("type") for m in media}
                kind = ("图文混合媒体" if len(kinds)>1 else "图片" if kinds=={"photo"} else
                        "视频" if kinds & {"video","animated_gif"} else "含媒体" if media else None)
                if kind is None:
                    # Legacy exports omit polls and cards. Only rule out photo/video.
                    kind = "无图片或视频"
                ext = insights.external_links(known[pid], entities, [m.get("url") for m in media])
                insights.record_format(db,pid,kind,ext)
                values = [int(post[k]) if str(post.get(k,"")).isdigit() else None for k in ("favorite_count","retweet_count")]
                if any(v is not None for v in values):
                    db.execute("""INSERT INTO own_export_actions VALUES(?,?,?,?) ON CONFLICT(post) DO UPDATE SET
                        exported=excluded.exported,likes=excluded.likes,reposts=excluded.reposts
                        WHERE excluded.exported>=exported""", (pid,at,*values))
                count += 1
    return count


if __name__ == "__main__":
    from app import LIVE
    from local_settings import load
    parser = argparse.ArgumentParser()
    parser.add_argument("data",type=Path)
    args = parser.parse_args()
    print("匹配主帖", import_archive(LIVE,args.data,load().get("expected_user_id")))
