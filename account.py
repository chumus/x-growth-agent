"""Read-only OAuth and bounded personal snapshots for the local X dashboard."""
import base64
from contextlib import contextmanager, closing
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import hmac
from http.client import IncompleteRead
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
from urllib import error, parse, request

import budget
import insights
import engine
import engagement
from local_settings import private_write


API = "https://api.x.com/2"
SCOPES = "tweet.read users.read offline.access"


class AccountError(ValueError):
    """Safe to show in the dashboard."""


class _NoBudget(AccountError):
    pass


class XError(AccountError):
    def __init__(self, status, detail=""):
        self.status = status
        self.detail = detail
        hints = {400: "检查授权码、回调地址或请求参数", 401: "请重新授权账号",
                 402: "请检查 X 开发者平台额度", 403: "请检查应用权限和授权账号",
                 429: "达到 X 限流，请稍后重试"}
        super().__init__("X 返回 HTTP %d，%s。" % (status, hints.get(status, "请稍后重试")))


class _NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def count_error_detail(payload):
    """Keep only the upstream diagnostic text, never headers or the response body."""
    if not isinstance(payload, dict):
        return ""
    errors = payload.get("errors")
    entries = [e for e in errors if isinstance(e, dict)] if isinstance(errors, list) else []
    messages = []
    for item in [*entries, payload]:
        message = item.get("detail") or item.get("message") or item.get("title")
        if isinstance(message, str) and message.strip():
            messages.append(" ".join(message.split()))
    return " · ".join(dict.fromkeys(messages))[:360]


def _request(url, *, params=None, form=None, headers=None):
    if params:
        url += "?" + parse.urlencode(params)
    body = parse.urlencode(form).encode() if form is not None else None
    req = request.Request(url, data=body, headers=headers or {})
    try:
        with request.build_opener(_NoRedirect).open(req, timeout=15) as response:
            data = json.load(response)
    except error.HTTPError as exc:
        status = exc.code
        detail = ""
        try:
            if req.full_url.split("?", 1)[0] == API + "/tweets/counts/recent":
                detail = count_error_detail(json.loads(exc.read(16384)))
        except (ValueError, OSError, IncompleteRead):
            pass  # An absent or unreadable error body still has an HTTP status.
        finally:
            exc.close()
        raise XError(status, detail) from None
    except TimeoutError:
        raise AccountError("连接 X 超时，请稍后重试。") from None
    except error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise AccountError("连接 X 超时，请稍后重试。") from None
        raise AccountError("无法连接 X，请检查本机网络或代理。") from None
    except IncompleteRead:
        raise AccountError("X 响应在传输中断开，请稍后重试。") from None
    except (OSError, ValueError):
        raise AccountError("无法读取 X 响应，请检查本机网络和代理后重试。") from None
    if not isinstance(data, dict):
        raise AccountError("X 返回了无法识别的数据。")
    return data


def _iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Account:
    def __init__(self, config, db_path, secret_dir):
        self.config = config
        self.db = str(db_path)
        self.directory = Path(secret_dir) / "owner"
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.record = self.directory / "authorization.json"
        self.pending_lock = threading.Lock()
        self.pending = None
        self.message = ""
        self.suspend_auto = False
        with closing(self._connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS owner_days (
                    day TEXT PRIMARY KEY, used INTEGER NOT NULL DEFAULT 0,
                    saved INTEGER NOT NULL DEFAULT 0, followers INTEGER,
                    head_done INTEGER NOT NULL DEFAULT 0,
                    cursor TEXT, complete TEXT, mode TEXT, capped INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS owner_originals (
                    user_id TEXT PRIMARY KEY, completed TEXT NOT NULL, posts INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS owner_backfill (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), cursor TEXT
                );
            """)

    def _connect(self):
        db = sqlite3.connect(self.db, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def _load(self):
        try:
            with self.record.open(encoding="utf-8") as file:
                data = json.load(file)
        except FileNotFoundError:
            return {}
        except (ValueError, OSError):
            raise AccountError("无法读取本机账号授权文件，请检查文件权限与完整性。") from None
        if not isinstance(data, dict):
            raise AccountError("本机账号授权文件格式有误。")
        return data

    @contextmanager
    def _operation(self):
        # Serialize token rotation across dashboard requests and local processes.
        lock = os.open(str(self.directory / "sync.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AccountError("另一个账号同步正在进行，请稍后重试。") from None
            yield
        finally:
            os.close(lock)

    def _settings(self):
        client = self.config.get("client_id", "")
        uri = self.config.get("redirect_uri", "")
        parsed = parse.urlsplit(uri)
        if not client:
            raise AccountError("请先配置 X 应用的 OAuth 2.0 Client ID。")
        if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost", "::1")
                or not parsed.path or parsed.username or parsed.password or parsed.query or parsed.fragment):
            raise AccountError("请将回调地址设为本地 HTTP 地址，并与 X 应用登记的地址完全一致。")
        return client, uri

    def begin(self):
        client, uri = self._settings()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        with self.pending_lock:
            self.pending = (state, verifier, time.monotonic() + 600)
        return "https://x.com/i/oauth2/authorize?" + parse.urlencode({
            "response_type": "code", "client_id": client, "redirect_uri": uri, "scope": SCOPES,
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
        })

    def _exchange(self, form):
        client, _ = self._settings()
        header = {"Content-Type": "application/x-www-form-urlencoded"}
        secret = self.config.get("client_secret")
        if secret:
            # OAuth client authentication uses form-encoded ID and password.
            credentials = parse.quote_plus(client) + ":" + parse.quote_plus(secret)
            header["Authorization"] = "Basic " + base64.b64encode(credentials.encode()).decode()
        else:
            form["client_id"] = client
        return _request(API + "/oauth2/token", form=form, headers=header)

    def _token_record(self, response, old=None):
        previous = old or {}
        token = response.get("access_token")
        if not isinstance(token, str) or not token or any(c.isspace() for c in token):
            raise AccountError("X 未返回可用的访问令牌，请重新授权。")
        scopes = response.get("scope")
        if scopes and not set(SCOPES.split()).issubset(scopes.split()):
            raise AccountError("X 授权缺少读取帖子、用户资料或离线访问权限。")
        try:
            lifetime = int(response.get("expires_in", 7200))
        except (ValueError, TypeError):
            raise AccountError("X 授权响应中的到期时间无效。") from None
        refresh = response.get("refresh_token") or previous.get("refresh")
        if not isinstance(refresh, str) or not refresh:
            raise AccountError("X 未返回刷新令牌，请启用离线访问并重新授权。")
        return dict(previous, access=token, refresh=refresh, expires=time.time()+lifetime, reauth=False)

    def _read(self, path, token, params, maximum, unit, reservations=None, *, manual=False):
        # Reserve worst case before transport. An uncertain network outcome keeps its reservation.
        try:
            reservation = budget.reserve(self.db, maximum * unit, "个人复盘 " + path.split("/")[-1],
                                         self.config.get("cap_mills", budget.MAX_MILLS), manual=manual)
        except ValueError as exc:
            raise _NoBudget(str(exc)) from None
        if reservations is not None:
            reservations.append(reservation)
        try:
            data = _request(API + path, params=params, headers={"Authorization": "Bearer " + token})
        except XError as exc:
            if exc.status in (400, 401, 402, 403, 404, 429):
                budget.settle(self.db, reservation, 0)
            raise
        items = data.get("data")
        if isinstance(items, list):
            actual = len(items)
        elif isinstance(items, dict):
            actual = 1
        elif "errors" in data or (data.get("meta") or {}).get("result_count") == 0:
            actual = 0
        else:
            raise AccountError("X 未返回可识别的资源数量，已保留本次额度。")
        if actual > maximum:
            raise AccountError("X 返回的资源数超出本次请求上限，已保留预留额度。")
        budget.settle(self.db, reservation, actual * unit)
        if items is None and data.get("errors"):
            # A lookup batch may contain only deleted or inaccessible archived posts.
            requested = set(params["ids"].split(",")) if path == "/tweets" and "ids" in params else set()
            missing = {str(e.get("resource_id") or e.get("value")) for e in data["errors"] if isinstance(e,dict)}
            if not requested or missing != requested:
                raise AccountError("X 未返回可用数据，请检查账号授权和接口权限。")
        return data

    def callback(self, state, code):
        with self.pending_lock:
            pending = self.pending
            if not pending or not isinstance(state, str) or not hmac.compare_digest(
                    state.encode(), pending[0].encode()):
                raise AccountError("授权状态不匹配，请从本地看板重新发起授权。")
            self.pending = None
        if pending[2] < time.monotonic() or not code:
            raise AccountError("授权已过期或取消，请重新发起。")
        with self._operation():
            old = self._load()
            _, uri = self._settings()
            tokens = self._token_record(self._exchange({"grant_type": "authorization_code", "code": code,
                                                         "redirect_uri": uri, "code_verifier": pending[1]}))
            profile = self._read("/users/me", tokens["access"], {"user.fields": "username"}, 1, budget.USER_READ_MILLS).get("data") or {}
            uid = str(profile.get("id", ""))
            expected = str(self.config.get("expected_user_id") or "")
            if not uid.isascii() or not uid.isdecimal():
                raise AccountError("X 未返回可核对的账号 ID。")
            if (expected and expected != uid) or (old.get("user_id") and old["user_id"] != uid):
                raise AccountError("授权账号与本机绑定的账号不同，请切换 X 账号重试。")
            tokens.update(user_id=uid, username=profile.get("username", ""), client_id=self.config["client_id"])
            private_write(self.record, tokens)
            self.message = ""
            self.suspend_auto = False
        return self.status()

    def _access(self, tokens):
        if not tokens.get("user_id") or tokens.get("reauth") or tokens.get("client_id") != self.config.get("client_id"):
            raise AccountError("请先在本机完成个人账号的 X 只读授权。")
        expected = str(self.config.get("expected_user_id") or "")
        if expected and tokens["user_id"] != expected:
            raise AccountError("授权账号与配置中的账号不同，请检查配置。")
        if tokens["expires"] > time.time() + 60:
            return tokens["access"]
        try:
            fresh = self._token_record(self._exchange({"grant_type": "refresh_token",
                                                       "refresh_token": tokens["refresh"]}), tokens)
        except XError as exc:
            if exc.status in (400, 401, 403):
                private_write(self.record, dict(tokens, reauth=True))
                raise AccountError("X 只读授权失效，请在看板重新授权。") from None
            raise
        private_write(self.record, fresh)
        return fresh["access"]

    def _mode(self, tokens):
        expected = str(self.config.get("expected_user_id") or "")
        if (tokens.get("user_id") and not tokens.get("reauth") and
                tokens.get("client_id") == self.config.get("client_id") and
                (not expected or expected == tokens["user_id"])):
            return "private"
        if self.config.get("bearer") and expected.isascii() and expected.isdecimal():
            if tokens.get("user_id") and expected != tokens["user_id"]:
                return "unavailable"
            return "public"
        return "unavailable"

    def status(self):
        tokens = self._load()
        uid = tokens.get("user_id")
        mode = self._mode(tokens)
        day = datetime.now(timezone.utc).date().isoformat()
        with closing(self._connect()) as db:
            today = db.execute("SELECT * FROM owner_days WHERE day=?", (day,)).fetchone()
            latest = db.execute("SELECT max(complete) FROM owner_days").fetchone()[0]
            receipt = db.execute("SELECT value FROM engine_flags WHERE key=?",
                                 ("manual_receipt:" + str(uid),)).fetchone()
            balance = db.execute("SELECT value FROM engine_flags WHERE key='x_credit_balance'").fetchone()
        return {"official_balance": json.loads(balance[0]) if balance else None,
                "follower_read_mills": budget.USER_READ_MILLS, "last_sample_receipt": json.loads(receipt[0]) if receipt else None, "configured": bool(self.config.get("client_id")), "authorized": mode == "private", "mode": mode,
                "username": tokens.get("username"), "user_id": uid or self.config.get("expected_user_id"), "last_sync": latest,
                "used": today["used"] if today else 0, "limit": self._daily_limit(day),
                "message": self.message or ("需要重新授权。" if tokens.get("reauth") else ""),
                "redirect_uri": self.config.get("redirect_uri", "")}

    def sync(self):
        return self._run_sync(self._sync)

    def sample_followers(self):
        return self._run_sync(self._sample_followers)

    def _sample_followers(self):
        tokens = self._load()
        access = self._access(tokens)
        uid = tokens["user_id"]
        profile = self._read("/users/" + uid, access, {"user.fields": "public_metrics"},
                             1, budget.USER_READ_MILLS, manual=True).get("data") or {}
        count = (profile.get("public_metrics") or {}).get("followers_count")
        if str(profile.get("id")) != uid or engine._count(count) is None:
            raise AccountError("X 未返回当前账号的有效粉丝数。")
        engine.save_followers(self.db, count)
        self._credit_balance()
        return {"followers": count, "estimated_mills": budget.USER_READ_MILLS}

    def sample_window(self, hours, *, confirmed=False):
        if type(hours) is not int or hours < 0:
            raise AccountError("请选择有效的发帖范围。")
        if (hours == 0 or hours > 72) and confirmed is not True:
            end = int(time.time()) - 15 if hours else time.time()
            start = max(0, end-hours*3600) if hours else 0
            with closing(self._connect()) as db:
                n = db.execute("""SELECT count(*) FROM own_posts WHERE post_type IN ('post','quote')
                                  AND created>=? AND created<?""", (start,end)).fetchone()[0]
            if hours in (0,168) or n > 80:
                return {"confirmation_required": True, "hours": hours, "estimated_count": n}
        return self._run_sync(lambda: self._sample_with_receipt(hours))

    def _credit_balance(self):
        bearer = self.config.get("bearer")
        if not bearer:
            return None
        try:
            data = _request(API + "/usage/credits", headers={"Authorization": "Bearer " + bearer})
            value = (data.get("data") or {}).get("total_balance")
            mills = round(float(value) * 1000)
        except (AccountError, OSError, TypeError, ValueError, OverflowError):
            return None
        with closing(self._connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO engine_flags(key,value) VALUES('x_credit_balance',?)",
                       (json.dumps({"mills": mills, "at": engine._iso(time.time())}),))
        return mills

    def _sample_with_receipt(self, hours):
        reservations = []
        uid = self._load().get("user_id")
        before = self._credit_balance()
        result = {}
        try:
            result = self._sample_window(hours, reservations)
        finally:
            after = self._credit_balance() if before is not None else None
            with closing(self._connect()) as db, db:
                estimated = pending = 0
                for ticket in reservations:
                    mills, settled = db.execute("SELECT mills,settled FROM api_spending WHERE id=?",
                                                (ticket,)).fetchone()
                    if settled:
                        estimated += mills
                    else:
                        pending += mills
                receipt = {"at": engine._iso(time.time()), "hours": hours, "complete": bool(result),
                           "estimated_mills": estimated, "pending_mills": pending,
                           "balance_drop_mills": before - after if after is not None else None,
                           **result}
                db.execute("INSERT OR REPLACE INTO engine_flags(key,value) VALUES(?,?)",
                           ("manual_receipt:" + str(uid), json.dumps(receipt)))
        return receipt

    def _sample_window(self, hours, reservations):
        tokens = self._load()
        if self._mode(tokens) != "private":
            raise AccountError("请先连接要采样的 X 账号。")
        uid, access = tokens["user_id"], self._access(tokens)
        end = int(time.time()) - 15 if hours else time.time()
        start = max(0, end - hours * 3600) if hours else 0
        private_since = int(time.time()) - 30*86400
        key = "manual_window_v2:" + uid
        with closing(self._connect()) as db:
            known = dict(db.execute("""SELECT id,created FROM own_posts
                WHERE created>=? AND created<? AND post_type IN ('post','quote')""", (start, end)))
            previous = db.execute("SELECT value FROM engine_flags WHERE key=?", (key,)).fetchone()
            lo, hi = json.loads(previous[0]) if previous else (end, end)
            if hi < start or lo > end:
                lo = hi = end
            candidates = dict(known)
            depth = {}
            fresh, samples, need_detail = {}, {}, set()
            intervals = []
            # 全部归档只刷新已归档的 ID，不把它当作从零开始的无限时间线。
            gaps = ((max(hi,start), end), (start,min(lo,end))) if hours else ()
            for left, right in gaps:
                if left < private_since < right:
                    intervals.extend([(private_since, right), (left, private_since)])
                else:
                    intervals.append((left,right))
            for left, right in intervals:
                if left >= right:
                    continue
                # Older archives can contain individual posts without proving the interval is complete.
                mixed = any(left <= created < right for created in known.values())
                for posts, observed in self._window_pages(uid, access, left, right, mixed, reservations, public_only=right<=private_since):
                    for p in posts:
                        pid = str(p["id"])
                        depth[pid] = (p,observed)
                        kind = engine.classify_own(p)
                        if kind in ("reply", "repost"):
                            continue
                        if kind not in ("post", "quote"):
                            raise AccountError("X 未返回可核实的帖子类型，请重试。")
                        candidates[pid] = engine._ts(p["created_at"])
                        if pid in known:
                            self._take_exposure(samples, p, observed)
                        elif mixed:
                            need_detail.add(pid)
                        else:
                            fresh[pid] = (p, kind, observed)
            older_ids = {pid for pid in need_detail if candidates[pid] < private_since}
            for batch_ids,public_only in ((need_detail-older_ids,False),(older_ids,True)):
                for posts, observed in self._window_lookup(uid, access, batch_ids, reservations, detail=True, public_only=public_only):
                    for p in posts:
                        kind = engine.classify_own(p)
                        if kind not in ("post", "quote") or not start <= engine._ts(p["created_at"]) < end:
                            raise AccountError("新帖详情与时间线不一致，请重试。")
                        fresh[str(p["id"])] = (p, kind, observed)
            for posts, observed in self._window_lookup(uid, access, known.keys() - samples.keys(), reservations, detail=False):
                for p in posts:
                    depth[str(p["id"])] = (p,observed)
                    self._take_exposure(samples, p, observed)
            with db:
                for pid,(p,at) in depth.items():
                    if pid in known:
                        engagement.capture(db,p,at)
                    engagement.continuation(db,p,uid,at)
                for post, kind, observed in fresh.values():
                    engine.store_own(db, post, kind, observed, format_requested=True)
                for pid, (at, public) in samples.items():
                    db.execute("INSERT INTO own_samples(post,observed,impressions) VALUES(?,?,?)",
                               (pid, at, public["impression_count"]))
                    insights.record_actions(db, pid, at, public)
                if hours:
                    db.execute("INSERT OR REPLACE INTO engine_flags(key,value) VALUES(?,?)",
                               (key, json.dumps([min(lo,start), max(hi,end)])))
        self.message = ""
        return {"new": len(fresh), "updated": len(samples), "unavailable": len(candidates)-len(fresh)-len(samples),
                "through": engine._iso(end)}

    @staticmethod
    def _take_exposure(samples, post, observed):
        count = (post.get("public_metrics") or {}).get("impression_count")
        if type(count) is int and count >= 0:
            samples[str(post["id"])] = (observed, post["public_metrics"])

    def _window_pages(self, uid, access, left, right, mixed, reservations, *, public_only=False):
        fields = self.WINDOW_RELATIONS if mixed else (self.PUBLIC_WINDOW_FIELDS if public_only else self.WINDOW_FIELDS)
        page_size = 100
        params = {"start_time": engine._iso(left), "end_time": engine._iso(right),
                  "exclude":"replies,retweets", "tweet.fields":fields, "max_results":page_size}
        params = engagement.enriched(params,not public_only)
        cursors = set()
        while True:
            unit = budget.VERIFIED_OWN_POST_MILLS if self.config.get("owned_verified") else budget.POST_READ_MILLS
            page = self._read("/users/%s/tweets" % uid, access, params, page_size, unit, reservations, manual=True)
            posts = engagement.attach_media(page)
            meta = page.get("meta") or {}
            # Optional media data can be withheld without invalidating the post timeline.
            errors = [e for e in page.get("errors", [])
                      if not posts or (e.get("resource_type") != "media"
                                       and e.get("field") != "context_annotations")]
            if errors or meta.get("result_count") != len(posts):
                raise AccountError("时间线未完整返回，本次未更新采样窗口。")
            if any(p.get("author_id") != uid or not left <= engine._ts(p["created_at"]) < right for p in posts):
                raise AccountError("时间线作者或发布时间不匹配。")
            cursor = meta.get("next_token")
            yield posts, time.time()
            if not cursor:
                return
            if cursor in cursors:
                raise AccountError("时间线分页重复，请重试。")
            cursors.add(cursor)
            params["pagination_token"] = cursor

    WINDOW_RELATIONS = "author_id,created_at,conversation_id,in_reply_to_user_id,referenced_tweets,public_metrics"
    PUBLIC_WINDOW_FIELDS = WINDOW_RELATIONS + ",note_tweet,entities,attachments"
    WINDOW_FIELDS = PUBLIC_WINDOW_FIELDS + ",non_public_metrics"

    def _window_lookup(self, uid, access, ids, reservations, detail, *, public_only=False):
        ids = sorted(ids)
        for offset in range(0, len(ids), 100):
            batch = ids[offset:offset+100]
            fields = (self.PUBLIC_WINDOW_FIELDS if public_only else self.WINDOW_FIELDS) if detail else "author_id,public_metrics"
            params = engagement.enriched({"ids": ",".join(batch), "tweet.fields": fields},not public_only)
            response = self._read("/tweets", access, params,
                                  len(batch), budget.POST_READ_MILLS, reservations, manual=True)
            posts = engagement.attach_media(response)
            returned = {p.get("id") for p in posts}
            if not returned.issubset(batch) or any(p.get("author_id") != uid for p in posts):
                raise AccountError("批量查询返回了意外的帖子或作者。")
            if detail and returned != set(batch):
                raise AccountError("部分新帖详情暂不可读，本次未更新采样窗口。")
            yield posts, time.time()

    def engagement_state(self,include_items=True):
        uid=self._load().get("user_id") or self.config.get("expected_user_id")
        with closing(self._connect()) as db:
            state=engagement.read(db,uid,include_items)
        state["owned_verified"]=bool(self.config.get("owned_verified"))
        return state

    def follow_up(self, body):
        kind=body.get("action")
        tokens=self._load()
        uid=tokens.get("user_id")
        if not uid or self._mode(tokens)!="private":
            return {"message":"请先连接个人账号的只读授权。"}
        # Local flags never query X. The sync lock serializes paid reads and token rotation.
        if kind in ("handled","topic"):
            with closing(self._connect()) as db, db:
                engagement.mark(db,uid,body)
            return {}
        if kind not in ("mentions","quotes","analytics"):
            raise AccountError("未知的互动查询")
        target="" if kind=="mentions" else str(body.get("id",""))
        now=time.time()
        day=int(now//86400)
        with self._operation(), closing(self._connect()) as db:
            if kind!="mentions":
                row=db.execute("SELECT created FROM own_posts WHERE id=? AND post_type IN ('post','quote')",(target,)).fetchone()
                if not target.isdecimal() or not row:
                    raise AccountError("请选择已归档的主帖。")
                created=row[0]
            for checked in db.execute("""SELECT status,at FROM engage_checks WHERE owner=? AND kind=?
                    AND target IN (?, '*') ORDER BY at DESC""",(uid,kind,target)):
                if int(checked["at"]//86400)!=day: continue
                if checked["status"]=="denied":
                    return {"message":"当前授权暂未开放此接口，当日沿用权限检测结果。"}
                if kind=="analytics" or now-checked["at"]<60:
                    return {"message":"已显示本次缓存的结果。"}
            user_unit=budget.USER_READ_MILLS
            post_unit=budget.POST_READ_MILLS
            if kind=="analytics":
                limit=1
                start=max(created,now-30*86400)
                if int(start)>=int(now):
                    return {"message":"帖子刚刚发布，稍后再检测。"}
                path="/tweets/analytics"
                params={"ids":target,"start_time":engine._iso(start),"end_time":engine._iso(now),"granularity":"total",
                        "analytics.fields":"id,follows,detail_expands,impressions,timestamped_metrics"}
                maximum=post_unit
            else:
                limit=30 if kind=="mentions" else 20
                if kind=="mentions" and self.config.get("owned_verified"):
                    post_unit=budget.VERIFIED_OWN_POST_MILLS
                path="/users/"+uid+"/mentions" if kind=="mentions" else "/tweets/"+target+"/quote_tweets"
                params={"max_results":limit,"expansions":"author_id",
                        "tweet.fields":"author_id,created_at,conversation_id,in_reply_to_user_id,referenced_tweets,note_tweet,public_metrics",
                        "user.fields":"name,username,profile_image_url,public_metrics,verified,verified_type"}
                if kind=="mentions":
                    last=db.execute("""SELECT id FROM engage_items WHERE owner=? AND kind='mentions'
                                      ORDER BY length(id) DESC,id DESC LIMIT 1""",(uid,)).fetchone()
                    if last: params["since_id"]=last[0]
                maximum=limit*(post_unit+user_unit)
            ticket=None
            try:
                access=self._access(tokens)
                ticket=budget.reserve(self.db,maximum,"互动跟进 "+kind,manual=True)
                response=_request(API+path,params=params,headers={"Authorization":"Bearer "+access})
            except XError as exc:
                if ticket and exc.status in (400,401,402,403,404,429):
                    budget.settle(self.db,ticket,0)
                if exc.status not in (401,403,404): raise
                scope=target if exc.status==404 else "*"
                with db: engagement.record_check(db,uid,kind,scope,now,"denied")
                return {"message":"当前授权暂未开放此项，或该帖暂不可查询。"}
            posts=response.get("data") or []
            users=(response.get("includes") or {}).get("users",[])
            if (not isinstance(posts,list) or not isinstance(users,list) or len(posts)>limit or len(users)>limit
                    or any(not isinstance(row,dict) or not str(row.get("id","")).isdecimal() for row in posts+users)):
                raise AccountError("返回数据超出预期，已保留本次预算预留。")
            with db:
                estimated=engagement.billable(db,uid,day,posts,users,post_unit,user_unit)
                if kind=="analytics":
                    values=engagement.analytics_values(response,target)
                    values.update(start=start,end=now)
                    status="ok" if values["follows"] is not None else "partial"
                    engagement.record_check(db,uid,kind,target,now,status,values)
                else:
                    engagement.interaction_rows(db,uid,kind,target,response,now)
                    status="partial" if response.get("errors") else "ok"
                    engagement.record_check(db,uid,kind,target,now,status)
                budget.settle_in(db,ticket,estimated)
            return {"message":"本次返回 "+str(len(posts))+" 条；归档已更新。" if status=="ok" else "部分指标未返回，仅显示已取得的读数。"}

    def sync_originals(self):
        """Fill a pre-existing account's missing original posts once, within today's quota."""
        return self._run_sync(self._sync_originals)

    def _run_sync(self, operation):
        try:
            with self._operation():
                try:
                    summary = operation()
                except XError as exc:
                    tokens = self._load()
                    if exc.status == 401 and self._mode(tokens) == "private":
                        private_write(self.record, dict(tokens, reauth=True))
                    elif exc.status in (400, 401, 402, 403):
                        self.suspend_auto = True
                    raise
                self.suspend_auto = False
                return summary
        except AccountError as exc:
            self.message = str(exc)
            raise

    def _daily_limit(self, day):
        limit = int(self.config.get("own_limit", 30))
        # Optional five-read allowance for the UTC day restoring a legacy replies-only snapshot.
        return limit + 5 if self.config.get("originals_fill_day") == day else limit

    def _post_limit(self, mode, day):
        limit = self._daily_limit(day)
        return max(0, limit - 5) if mode == "public" else limit

    def _sync_originals(self):
        tokens = self._load()
        mode = self._mode(tokens)
        if mode == "unavailable":
            raise AccountError("请先配置公开账号或完成 X 只读授权。")
        uid = tokens["user_id"] if mode == "private" else str(self.config["expected_user_id"])
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        with closing(self._connect()) as db:
            prior = db.execute("SELECT * FROM owner_originals WHERE user_id=?", (uid,)).fetchone()
            if prior:
                return {"posts": 0, "synced_at": prior["completed"], "cached": True}
            with db:
                db.execute("INSERT OR IGNORE INTO owner_days(day) VALUES(?)", (day,))
            used = db.execute("SELECT used FROM owner_days WHERE day=?", (day,)).fetchone()[0]
            if self._post_limit(mode, day) - used < 5:
                raise AccountError("今日余下额度不足单次补采 5 条，公开读取还需为个人授权预留额度。")
            access = self._access(tokens) if mode == "private" else self.config["bearer"]
            _, _, saved = self._timeline(db, day, 5, now, access, uid, mode, mark_originals=True)
            self.message = ""
            return {"posts": saved, "synced_at": _iso(now), "cached": False}

    def _sync(self):
        tokens = self._load()
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        if self._daily_limit(day) < 5:
            raise AccountError("个人复盘的每日帖子额度至少需要 5 条。")
        with closing(self._connect()) as db:
            with db:
                db.execute("INSERT OR IGNORE INTO owner_days(day) VALUES(?)", (day,))
            row = db.execute("SELECT * FROM owner_days WHERE day=?", (day,)).fetchone()
            mode = self._mode(tokens)
            if mode == "unavailable":
                raise AccountError("请配置应用凭据及个人账号 ID，或先完成只读授权。")
            if mode == "private" and row["mode"] == "public":
                with db:
                    db.execute("UPDATE owner_days SET head_done=0,cursor=NULL,complete=NULL WHERE day=?", (day,))
            elif row["complete"] and not (row["capped"] and self._post_limit(mode, day) - row["used"] >= 5):
                return self._summary(db, row)
            uid = tokens["user_id"] if mode == "private" else str(self.config["expected_user_id"])
            access = self._access(tokens) if mode == "private" else self.config["bearer"]
            with db:
                db.execute("UPDATE owner_days SET mode=? WHERE day=?", (mode, day))
            if row["followers"] is None:
                path = "/users/me" if mode == "private" else "/users/" + uid
                profile = self._read(path, access, {"user.fields": "public_metrics"}, 1, budget.USER_READ_MILLS).get("data") or {}
                if str(profile.get("id") or "") != uid:
                    raise AccountError("账号身份未通过校验，请检查授权。")
                followers = (profile.get("public_metrics") or {}).get("followers_count")
                if type(followers) is not int or followers < 0:
                    raise AccountError("X 没有返回粉丝总数，本次不生成粉丝快照。")
                engine.save_followers(self.db, followers)
                with db:
                    db.execute("UPDATE owner_days SET followers=? WHERE day=?", (followers, day))
            while True:
                row = db.execute("SELECT * FROM owner_days WHERE day=?", (day,)).fetchone()
                # In public mode keep five daily slots for an immediate OAuth upgrade.
                effective_limit = self._post_limit(mode, day)
                remaining = effective_limit - row["used"]
                if remaining < 5 or (row["head_done"] and not row["cursor"]):
                    break
                # Keep part of the daily budget for rotating older posts still inside the private window.
                count = min(100, remaining)
                if not row["head_done"] and effective_limit >= 10:
                    count = min(count, effective_limit - max(5, effective_limit // 3))
                self._page(db, row, count, now, access, uid, mode)
            capped = bool(row["cursor"] or (not row["head_done"] and remaining < 5))
            with db:
                db.execute("UPDATE owner_days SET capped=?,complete=? WHERE day=?", (capped, _iso(datetime.now(timezone.utc)), day))
            row = db.execute("SELECT * FROM owner_days WHERE day=?", (day,)).fetchone()
            self.message = ""
            return self._summary(db, row)

    def _timeline(self, db, day, count, now, access, uid, mode, before=None, mark_originals=False):
        params = {"start_time": _iso(now-timedelta(days=30)+timedelta(minutes=2)),
                  "tweet.fields": ("created_at,author_id,conversation_id,in_reply_to_user_id,"
                                   "referenced_tweets,public_metrics,entities,attachments,note_tweet"),
                  "exclude": "retweets,replies", "max_results": str(count)}
        if mode == "private":
            params["tweet.fields"] += ",non_public_metrics"
        params = engagement.enriched(params,mode=="private")
        if before:
            params["until_id"] = before
        with db:
            db.execute("UPDATE owner_days SET used=used+? WHERE day=?", (count, day))
        unit = (budget.VERIFIED_OWN_POST_MILLS if mode == "private" and self.config.get("owned_verified")
                else budget.POST_READ_MILLS)
        try:
            data = self._read("/users/%s/tweets" % uid, access, params, count, unit)
        except (_NoBudget, XError) as exc:
            if isinstance(exc, _NoBudget) or exc.status in (400, 401, 402, 403, 404, 429):
                with db:
                    db.execute("UPDATE owner_days SET used=used-? WHERE day=?", (count, day))
            raise
        items = engagement.attach_media(data)
        if not isinstance(items, list):
            raise AccountError("X 的时间线格式有误，已保留本次额度。")
        for post in items:
            if not isinstance(post, dict) or not all(post.get(key) for key in ("id", "text", "created_at")):
                raise AccountError("时间线含有无法归档的帖子，请稍后重试。")
            if str(post.get("author_id")) != uid:
                raise AccountError("时间线包含无法核对作者的帖子。")
        saved = sum(engine.save_own(self.db, post, format_requested=True) for post in items)
        with db:
            db.execute("UPDATE owner_days SET used=used-?+?,saved=saved+? WHERE day=?",
                       (count, len(items), saved, day))
            if mark_originals:
                db.execute("INSERT OR IGNORE INTO owner_originals VALUES(?,?,?)", (uid, _iso(now), saved))
        return items, data.get("meta") or {}, saved

    def _page(self, db, row, count, now, access, uid, mode):
        items, meta, _ = self._timeline(db, row["day"], count, now, access, uid, mode, row["cursor"],
                                        mark_originals=not row["head_done"] and not row["cursor"])
        cursor = None
        if items and meta.get("next_token"):
            cursor = str(meta.get("oldest_id") or items[-1]["id"])
            if not cursor.isascii() or not cursor.isdecimal() or (row["cursor"] and int(cursor) >= int(row["cursor"])):
                raise AccountError("X 返回的翻页位置无效。")
            if not row["head_done"]:
                prior = db.execute("SELECT cursor FROM owner_backfill WHERE singleton=1").fetchone()
                if prior and prior[0]:
                    cursor = str(min(int(cursor), int(prior[0])))
        with db:
            db.execute("UPDATE owner_days SET head_done=1,cursor=? WHERE day=?", (cursor, row["day"]))
            db.execute("INSERT OR REPLACE INTO owner_backfill(singleton,cursor) VALUES(1,?)", (cursor,))

    @staticmethod
    def _summary(db, row):
        # Older daily counters include replies and repeated public/private reads of the same post.
        since = datetime.fromisoformat(row["day"]).replace(tzinfo=timezone.utc).timestamp()
        saved = db.execute("""SELECT count(DISTINCT s.post)
                              FROM own_samples s JOIN own_posts p ON p.id=s.post
                              WHERE p.post_type IN ('post','quote')
                                AND s.observed>=? AND s.observed<?""",
                           (since, since+86400)).fetchone()[0]
        return {"posts": saved, "followers": row["followers"], "synced_at": row["complete"],
                "capped": bool(row["capped"]), "window_days": 30, "mode": row["mode"]}

    def run(self, stop_event):
        """Called only during an explicitly enabled live session."""
        while not stop_event.is_set():
            try:
                if not self.suspend_auto and self.status()["mode"] in ("private", "public"):
                    self.sync()
            except AccountError as exc:
                self.message = str(exc)
            except (sqlite3.Error, OSError):
                self.message = "账号同步无法完成，请检查本机数据库和目录权限。"
            if stop_event.wait(900):
                return
