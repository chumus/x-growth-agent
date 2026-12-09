"""X Filtered Stream and snapshot collection. Uses macOS/system proxy settings."""
import contextlib
import datetime as dt
import email.utils
import fcntl
import http.client
import json
import os
import re
import socket
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import budget
import engine


BASE = "https://api.x.com/2/"
RULES = "tweets/search/stream/rules"
STREAM = "tweets/search/stream"
HANDLE = re.compile(r"[A-Za-z0-9_]{1,15}\Z")
POST_FIELDS = "id,text,created_at,author_id,entities,public_metrics,referenced_tweets,note_tweet"


def utc_day():
    return dt.datetime.now(dt.timezone.utc).date().isoformat()


class CollectionError(Exception):
    def __init__(self, message, *, retry=None, http_status=None):
        super().__init__(message)
        self.retry = retry
        self.http_status = http_status


def retry_delay(headers):
    wait = 0
    value = headers.get("Retry-After", "")
    try:
        wait = float(value)
    except ValueError:
        if value:
            try:
                wait = email.utils.parsedate_to_datetime(value).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                pass
    try:
        wait = max(wait, float(headers.get("x-rate-limit-reset", "")) - time.time())
    except ValueError:
        pass
    return max(1, wait + 1) if wait > 0 else 60


class Collector:
    def __init__(self, config, db_path):
        self.path = db_path
        self.bearer = str(config.get("bearer") or "").strip()
        self.sources = {}
        for entry in config.get("sources", []):
            handle = str(entry.get("handle", "")).strip().lstrip("@").lower()
            if not HANDLE.fullmatch(handle) or entry.get("kind") not in ("official", "insider", "peer"):
                raise ValueError("信源需填写有效 X 用户名与类型")
            if handle in self.sources:
                raise ValueError("信源用户名重复")
            self.sources[handle] = dict(entry, handle=handle)
        self.group_poll = bool(config.get("group_poll", False))
        self.mode = config.get("mode", "poll")
        if self.mode not in ("poll", "stream"):
            raise ValueError("请选择轮询或实时流模式")
        if self.mode == "stream" and not config.get("provider_capped"):
            raise ValueError("使用实时流前，请先在 X 开发者控制台设置消费上限，再明确启用实时流")
        self.cap_mills = int(config.get("cap_mills", budget.MAX_MILLS))
        self.limit = int(config.get("daily_limit", 25))
        if self.limit < (10 if self.mode == "poll" else 1):
            raise ValueError("轮询模式每日公开帖上限至少 10 条，实时流至少 1 条")
        self.lock = threading.Lock()
        self.info = dict(state="idle", message="等待启动", stream="未连接", samples="待启动",
                         last_post_at=None, last_sample_at=None)
        self.active_response = None
        self.suppressed = {}
        self.poll_index = 0
        self.group_lookup_denied = False
        self.ready = threading.Event()
        self.fatal_note = None
        with self._db() as con:
            con.executescript("""
                CREATE TABLE IF NOT EXISTS collector_usage (
                    day TEXT NOT NULL, post_id TEXT NOT NULL, PRIMARY KEY(day,post_id)
                );
                CREATE TABLE IF NOT EXISTS collector_poll (
                    handle TEXT PRIMARY KEY, since REAL NOT NULL, until REAL,
                    before_id TEXT, gap_at REAL
                );
                CREATE TABLE IF NOT EXISTS collector_authors (
                    handle TEXT PRIMARY KEY, author_id TEXT, checked REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collector_author_rechecks (
                    handle TEXT PRIMARY KEY, due REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS collector_namespace (
                    id INTEGER PRIMARY KEY CHECK(id=1), prefix TEXT NOT NULL
                );
            """)
            con.execute("INSERT OR IGNORE INTO collector_namespace VALUES(1,?)",
                        ("x-growth-" + uuid.uuid4().hex[:12] + ":",))
            self.prefix = con.execute("SELECT prefix FROM collector_namespace WHERE id=1").fetchone()[0]

    @contextlib.contextmanager
    def _db(self):
        with contextlib.closing(sqlite3.connect(self.path, timeout=10)) as con, con:
            yield con

    @contextlib.contextmanager
    def public_reads(self):
        """Serialize daily capacity checks and returned-ID accounting across live and one-off reads."""
        path = os.path.realpath(os.fspath(self.path)) + ".public-read.lock"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_RDWR, 0o600), "rb+") as guard:
            fcntl.flock(guard.fileno(), fcntl.LOCK_EX)
            yield

    def _update(self, **items):
        with self.lock:
            self.info.update(items)

    def _usage(self):
        with self._db() as con:
            return con.execute("SELECT count(*) FROM collector_usage WHERE day=?", (utc_day(),)).fetchone()[0]

    def status(self):
        with self.lock:
            info = self.info.copy()
        return dict(info, usage=self._usage(), daily_limit=self.limit, mode=self.mode)

    def _admit(self, ids, commit=True):
        """Reserve lookup IDs before billing, sharing the same atomic budget as stream reads."""
        day = utc_day()
        with self._db() as con:
            con.execute("BEGIN IMMEDIATE")
            used = con.execute("SELECT count(*) FROM collector_usage WHERE day=?", (day,)).fetchone()[0]
            admitted = []
            for post_id in dict.fromkeys(ids):
                known = con.execute("SELECT 1 FROM collector_usage WHERE day=? AND post_id=?",
                                    (day, post_id)).fetchone()
                if not known:
                    if used >= self.limit:
                        continue
                    if commit:
                        con.execute("INSERT INTO collector_usage VALUES(?,?)", (day, post_id))
                    used += 1
                admitted.append(post_id)
            return admitted

    def _open(self, path, *, params=None, body=None, timeout=15):
        url = BASE + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(url, data=data, headers={"User-Agent": "XGrowthAgent/1"})
        request.add_unredirected_header("Authorization", "Bearer " + self.bearer)
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            with contextlib.closing(exc):
                code = exc.code
                if code == 429:
                    raise CollectionError("X 限流，等待重试（429）", retry=retry_delay(exc.headers), http_status=code) from None
                if code >= 500 or code == 408:
                    raise CollectionError("X 服务暂不可用（HTTP %d）" % code, retry=5) from None
                detail = {400: "请检查信源规则和请求字段", 401: "请检查应用 Bearer Token",
                          402: "请检查 API 余额和消费上限", 403: "请检查应用权限与端点访问资格",
                          409: "请检查应用是否已有活跃的流连接"}.get(code, "请检查应用和接口权限")
                if code == 402:
                    try:
                        payload = json.loads(exc.read(8192))
                        problem = str(payload.get("type", "")).rstrip("/").split("/")[-1]
                        if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", problem):
                            detail += "（%s）" % problem
                    except (ValueError, AttributeError, OSError):
                        pass
                raise CollectionError("X 请求失败（HTTP %d），%s" % (code, detail), http_status=code) from None

    def _json(self, path, **kwargs):
        with self._open(path, **kwargs) as response:
            return json.load(response)

    def _sync_rules(self, stop):
        active = []
        page = {}
        while not stop.is_set():
            payload = self._json(RULES, params=page)
            if payload.get("errors"):
                raise CollectionError("X 未能列出实时规则，请检查开发者控制台")
            active.extend(payload.get("data") or [])
            token = payload.get("meta", {}).get("next_token")
            if not token:
                break
            page = {"pagination_token": token}
        if stop.is_set():
            return
        if any(not (rule.get("tag") or "").startswith(self.prefix) for rule in active):
            raise CollectionError("此应用已有其他实时流规则。请选择本工具专用的应用，已有规则已保留。")
        desired = {self.prefix + h: "from:%s -is:retweet -is:reply" % h for h in self.sources}
        remaining = desired.copy()
        stale = []
        for rule in active:
            tag = rule["tag"]
            if tag in remaining and rule["value"] == remaining[tag]:
                del remaining[tag]
            else:
                stale.append(rule["id"])
        # A conflicting old expression may prevent insertion until it is removed.
        operations = []
        if stale:
            operations.append({"delete": {"ids": stale}})
        if remaining:
            operations.append({"add": [{"value": v, "tag": k} for k, v in remaining.items()]})
        for change in operations:
            if stop.is_set():
                return
            result = self._json(RULES, body=change)
            if result.get("errors") or any(v for k, v in result.get("meta", {}).get("summary", {}).items()
                                           if k in ("not_created", "not_deleted", "invalid")):
                raise CollectionError("X 拒绝部分信源规则，请核对用户名和开发者控制台后重新启动")

    def _paid_json(self, path, params, mills, purpose):
        # A definitive rejection returned no resources. A lost response might have been billed.
        ticket = budget.reserve(self.path, mills, purpose, cap_mills=self.cap_mills)
        try:
            payload = self._json(path, params=params)
        except CollectionError as exc:
            if exc.http_status in (400, 401, 402, 403, 404, 429):
                budget.settle(self.path, ticket, 0)
            raise
        if not isinstance(payload, dict):
            raise CollectionError("X 响应格式异常，已保留本次预算预留")
        return ticket, payload

    def _counted_posts(self, path, params, maximum, purpose):
        ticket, payload = self._paid_json(path, params, budget.POST_READ_MILLS * maximum, purpose)
        rows = payload.get("data") or []
        if not isinstance(rows, list) or len(rows) > maximum:
            raise CollectionError("X 返回的帖子数量异常，已保留本次预算预留")
        if path == "tweets/search/recent" and payload.get("meta", {}).get("result_count") != len(rows):
            raise CollectionError("X 搜索返回的计数与内容不一致，已保留本次预算预留")
        if path == "tweets" and not rows and not payload.get("errors") and "data" not in payload:
            raise CollectionError("X 未返回可确认的指标结果，已保留本次预算预留")
        if not rows and payload.get("errors") and "result_count" not in payload.get("meta", {}):
            # Per-ID lookup may legitimately return only 404/authorization item errors.
            if path != "tweets" or not all(e.get("resource_id") or e.get("value")
                                           for e in payload["errors"]):
                raise CollectionError("X 未返回可确认的帖子结果，已保留本次预算预留")
        budget.settle(self.path, ticket, budget.POST_READ_MILLS * len(rows))
        return payload

    def _resolve_authors(self, now):
        # Map by returned username, never by the response order. Missing users are retried daily.
        with self._db() as con:
            cached = {h: (uid, checked) for h, uid, checked in con.execute(
                "SELECT handle,author_id,checked FROM collector_authors") if h in self.sources}
            recheck = {h for (h,) in con.execute("SELECT handle FROM collector_author_rechecks WHERE due<=?", (now,))}
        pending = [h for h in sorted(self.sources)
                   if h not in cached or h in recheck or (not cached[h][0] and now - cached[h][1] >= 86400)]
        for offset in range(0, len(pending), 100):
            batch = pending[offset:offset+100]
            ticket, payload = self._paid_json("users/by", {"usernames": ",".join(batch)},
                                             budget.USER_READ_MILLS * len(batch), "核对公开信源账号")
            rows = payload.get("data", [])
            errors = payload.get("errors") or []
            if not isinstance(rows, list) or len(rows) > len(batch):
                raise CollectionError("X 的信源资料数量异常，已保留本次预算预留")
            # A partial response may contain a user-not-found error for each unresolved name.
            if not rows and not errors:
                raise CollectionError("X 未返回可确认的账号结果，已保留本次预算预留")
            found = {}
            for user in rows:
                if not isinstance(user, dict):
                    raise CollectionError("X 返回了无法核对的信源资料")
                handle = str(user.get("username", "")).lower()
                uid = str(user.get("id", ""))
                if handle not in batch or handle in found or not uid.isascii() or not uid.isdecimal() or uid in found.values():
                    raise CollectionError("X 返回的账号与请求未能逐一匹配，已保留本次预算预留")
                found[handle] = uid
            missing = set(batch) - found.keys()
            if missing and not all(any(isinstance(e, dict) and h == str(e.get("value") or e.get("resource_id") or "").lower()
                                       for e in errors) for h in missing):
                raise CollectionError("X 未确认部分账号的查询结果，已保留本次预算预留")
            budget.settle(self.path, ticket, budget.USER_READ_MILLS * len(rows))
            with self._db() as con:
                for h in batch:
                    cached[h] = (found.get(h), now)
                    con.execute("INSERT OR REPLACE INTO collector_authors VALUES(?,?,?)", (h, found.get(h), now))
                    con.execute("DELETE FROM collector_author_rechecks WHERE handle=?", (h,))
        return {h: cached[h][0] for h in sorted(self.sources)}

    def _queries(self, now):
        if self.group_poll and len(self.sources) >= 2 and not self.group_lookup_denied:
            try:
                with self.public_reads():
                    authors = self._resolve_authors(now)
            except CollectionError as exc:
                if exc.http_status not in (403, 404):
                    raise
                self.group_lookup_denied = True
        if not self.group_poll or len(self.sources) < 2 or self.group_lookup_denied:
            return [(h, "from:%s -is:retweet -is:reply" % h, [h], None) for h in self.sources], []
        groups, current = [], []
        suffix = " -is:retweet -is:reply"

        def query(handles):
            return "(" + " OR ".join("from:" + h for h in handles) + ")" + suffix

        for h, uid in authors.items():
            if uid is None:
                continue
            if current and len(query(current + [h])) > 512:
                groups.append(current)
                current = []
            current.append(h)
        if current:
            groups.append(current)
        queries = []
        for handles in groups:
            by_id = {authors[h]: h for h in handles}
            if len(by_id) != len(handles):
                raise CollectionError("多个信源关联到相同账号，请核对配置。")
            key = "group:" + ",".join(h+"="+authors[h] for h in handles)
            queries.append((key, query(handles), handles, by_id))
        return queries, [h for h, uid in authors.items() if uid is None]

    def _poll_cycle(self, stop):
        if self._usage() + 10 > self.limit:
            self._update(state="paused", message="今日可用额度不足 X 单次查询下限 10 条，北京时间 08:00 重置",
                         stream="等待公开帖读取额度")
            return 15
        now = time.time()
        queries, missing = self._queries(now)
        warning = "；暂未核对 " + "、".join("@" + h for h in missing) + "，24 小时后重试" if missing else ""
        if self.group_lookup_denied:
            warning += "；账号核验接口不可用，已切换逐个信源查询"
        if not queries:
            self._update(state="paused", message="没有已核对的信源"+warning, stream="等待信源核验")
            return 300
        cursor_key, expression, handles, by_id = queries[self.poll_index % len(queries)]
        self.poll_index = (self.poll_index + 1) % len(queries)
        # X recent search covers seven days; allow a margin for indexing and processing.
        with self._db() as con:
            con.execute("INSERT OR IGNORE INTO collector_poll(handle,since) VALUES(?,?)", (cursor_key, now - 600))
            since, until, before, gap = con.execute(
                "SELECT since,until,before_id,gap_at FROM collector_poll WHERE handle=?", (cursor_key,)
            ).fetchone()
            if since < now - 7 * 86400 + 120:
                since, until, before, gap = now - 7 * 86400 + 120, None, None, now
                con.execute("UPDATE collector_poll SET since=?, until=NULL,before_id=NULL,gap_at=? WHERE handle=?",
                            (since, gap, cursor_key))
            if until is None:
                until = int(now - 20)
                if until - since < 10:
                    return 10
                con.execute("UPDATE collector_poll SET until=? WHERE handle=?", (until, cursor_key))
        def iso(value):
            return dt.datetime.fromtimestamp(int(value), dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        params = {"query": expression, "tweet.fields": POST_FIELDS,
                  "max_results": 10, "sort_order": "recency", "start_time": iso(since)}
        # Freeze the upper bound. Walk back from the oldest ID to finish a busy window
        # before advancing its time watermark, including when a restart interrupts paging.
        if before:
            params["until_id"] = before
        else:
            params["end_time"] = iso(until)
        if stop.is_set():
            return 0
        with self.public_reads():
            if self._usage() + 10 > self.limit or stop.is_set():
                return 10
            payload = self._counted_posts("tweets/search/recent", params, 10, "公开信源轮询")
            rows = payload.get("data") or []
            self._admit([str(post["id"]) for post in rows])
        unmatched = 0
        for post in reversed(rows):
            handle = handles[0] if by_id is None else by_id.get(str(post.get("author_id") or ""))
            if handle is None:
                unmatched += 1
                continue
            engine.ingest(self.path, post, self.sources[handle])
        meta = payload.get("meta", {})
        if meta.get("next_token"):
            oldest = str(meta.get("oldest_id") or min(int(row["id"]) for row in rows))
            if not oldest.isdigit() or (before and int(oldest) >= int(before)):
                raise CollectionError("X 分页未向前推进，已保留当前进度")
            with self._db() as con:
                con.execute("UPDATE collector_poll SET before_id=? WHERE handle=?", (oldest, cursor_key))
        else:
            with self._db() as con:
                con.execute("UPDATE collector_poll SET since=until,until=NULL,before_id=NULL WHERE handle=?", (cursor_key,))
        label = "@" + handles[0] if len(handles) == 1 else "%d 个信源" % len(handles)
        status = "正在轮询 %s，最近一批 %d 条" % (label, len(rows)) + warning
        if unmatched:
            status += "；%d 条作者 ID 未匹配，已跳过，请核对信源用户名" % unmatched
            with self._db() as con:
                # If a handle changed ownership, schedule identity verification no more than hourly.
                con.executemany("""INSERT OR IGNORE INTO collector_author_rechecks(handle,due)
                                   SELECT handle,checked+3600 FROM collector_authors WHERE handle=?""",
                                [(h,) for h in handles])
        if gap:
            status += "；此信源历史曾超过七天可补采范围"
        self._update(state="running", message="按预算轮询信源", stream=status)
        if len(rows) > unmatched:
            self._update(last_post_at=dt.datetime.now(dt.timezone.utc).isoformat())
        return 12

    def _handle_message(self, payload):
        if payload.get("errors") or payload.get("disconnect"):
            raise CollectionError("X 已中断实时流，稍后重连", retry=5)
        post = payload.get("data")
        if not isinstance(post, dict) or not post.get("id"):
            return
        admitted = self._admit([str(post["id"])])
        rules = payload.get("matching_rules") or []
        handles = [(rule.get("tag") or "")[len(self.prefix):] for rule in rules
                   if (rule.get("tag") or "").startswith(self.prefix)]
        if not handles or len(handles) != len(rules) or any(h not in self.sources for h in handles):
            raise CollectionError("实时规则已在其他位置更改，采集已暂停。请核对应用规则。")
        if admitted:
            engine.ingest(self.path, post, self.sources[handles[0]])
            self._update(last_post_at=dt.datetime.now(dt.timezone.utc).isoformat())

    def _stream_session(self, stop):
        if not self.ready.is_set():
            self._sync_rules(stop)
            self.ready.set()
            needs_sync = False
        else:
            needs_sync = True
        if self._usage() >= self.limit:
            self._update(state="paused", message="今日公开帖额度已用完，北京时间 08:00 重置", stream="达到每日上限")
            return 15
        if needs_sync:
            self._sync_rules(stop)
        if stop.is_set():
            return 0
        with self._open(STREAM, params={"tweet.fields": POST_FIELDS}, timeout=45) as response:
            with self.lock:
                self.active_response = response
            try:
                self._update(state="running", message="正在监控所选信源", stream="已连接")
                while not stop.is_set() and self._usage() < self.limit:
                    line = response.readline(2 * 1024 * 1024)
                    if not line:
                        raise CollectionError("实时流连接已结束，稍后重连", retry=3)
                    if line.strip() and not stop.is_set():
                        self._handle_message(json.loads(line))
            finally:
                with self.lock:
                    self.active_response = None
        return 0

    def _sample_cycle(self, stop):
        now = time.monotonic()
        self.suppressed = {k: v for k, v in self.suppressed.items() if v > now}
        due = engine.due(self.path, limit=100 + len(self.suppressed))
        ids = [str(i) for i in due if str(i) not in self.suppressed][:100]
        if not ids:
            self._update(samples="等待采样窗口")
            return 12
        with self.public_reads():
            remaining = max(0, self.cap_mills - budget.status(self.path)["used_mills"])
            ids = self._admit(ids, commit=False)
            if not ids:
                self._update(samples="等待次日读取额度")
                return 15
            if remaining < budget.POST_READ_MILLS:
                raise budget.BudgetError("等待可用预算")
            ids = ids[:remaining // budget.POST_READ_MILLS]
            if stop.is_set():
                return 0
            payload = self._counted_posts("tweets", {"ids": ",".join(ids), "tweet.fields": "public_metrics"},
                                          len(ids), "公开互动定时采样")
            self._admit([str(row["id"]) for row in payload.get("data") or []])
        seen = set()
        saved = 0
        observed = time.time()
        for post in payload.get("data") or []:
            pid = str(post["id"])
            if pid in ids and post.get("public_metrics"):
                saved += int(engine.sample(self.path, pid, post["public_metrics"], observed_at=observed))
                seen.add(pid)
        for pid in set(ids) - seen:
            self.suppressed[pid] = time.monotonic() + 900
        self._update(samples="已保存 %d 条采样，本批暂不可读 %d 条" % (saved, len(ids) - len(seen)))
        if saved:
            self._update(last_sample_at=dt.datetime.now(dt.timezone.utc).isoformat())
        return 12

    def _worker(self, stop, sampler=False):
        operation = self._sample_cycle if sampler else (
            self._poll_cycle if self.mode == "poll" else self._stream_session)
        key = "samples" if sampler else "stream"
        failures = 0
        while not stop.is_set():
            started = time.monotonic()
            try:
                pause = operation(stop)
                failures = 0
            except budget.BudgetError:
                note = "当月或近 31 天预算不足，稍后自动检查"
                if sampler:
                    self._update(samples=note)
                else:
                    self._update(state="paused", message=note, stream=note)
                pause = 60
            except Exception as exc:
                if stop.is_set():
                    break
                transient = isinstance(exc, (OSError, http.client.HTTPException, json.JSONDecodeError))
                retry = 3 if transient else None
                if isinstance(exc, CollectionError):
                    note = str(exc)
                    retry = exc.retry
                elif transient:
                    note = "网络或响应异常，稍后重试；请检查系统代理和网络"
                else:
                    note = "本地存储或数据格式异常（%s），请检查运行目录与磁盘" % type(exc).__name__
                if retry is None:
                    self.fatal_note = note
                    self._update(state="error", message=note, **{key: note})
                    stop.set()
                    break
                failures = 0 if time.monotonic() - started > 60 else failures + 1
                pause = max(retry, min(300, 2 ** min(failures, 9)))
                if sampler:
                    self._update(samples=note)
                else:
                    self._update(state="retrying", message=note, stream=note)
            stop.wait(pause)

    def run(self, stop_event):
        if not self.bearer or not self.sources:
            self._update(state="error", message="请先配置应用 Bearer Token 和至少一个信源")
            return
        engine.init(self.path)
        self._update(state="starting", message="正在启动公开采集", stream="连接中", samples="等待采样窗口")
        if self.mode == "poll":
            self.ready.set()
        # Validate the app/rules before any sample lookup can spend an unrelated app's credits.
        # The first stream worker owns rule validation; sampler waits for that confirmation.
        def sample_when_connected():
            while not stop_event.is_set():
                if self.ready.is_set():
                    self._worker(stop_event, sampler=True)
                    return
                stop_event.wait(0.5)

        workers = [threading.Thread(target=self._worker, args=(stop_event,), daemon=True),
                   threading.Thread(target=sample_when_connected, daemon=True)]
        for worker in workers:
            worker.start()
        stop_event.wait()
        with self.lock:
            response = self.active_response
        # Interrupt a pending HTTPResponse.readline immediately on explicit stop.
        sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)
        for worker in workers:
            worker.join()
        if self.fatal_note:
            self._update(state="error", message=self.fatal_note)
        else:
            self._update(state="stopped", message="公开采集已停止", stream="已断开", samples="已停止")
