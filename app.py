"""Loopback-only dashboard and background jobs for X Growth Agent."""
import argparse
import datetime
import hmac
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import analyst
import budget
import radar
import engine
import growth_review
import peer_bootstrap
import series
from account import Account, AccountError
from collector import Collector
from local_settings import STATE, load, save, sources

ROOT = Path(__file__).resolve().parent
LIVE, DEMO = STATE/"live.sqlite3", STATE/"demo.sqlite3"
DASH_PORT = 8877
SERVE_BACKEND_PORT = 18877


class Runtime:
    def __init__(self, port):
        self.port = port
        self.origin = "http://127.0.0.1:" + str(port)
        self.token = secrets.token_urlsafe(32)
        self.lock = threading.RLock()
        self.config = dict(load(), enabled=False, own_enabled=False)
        self.ai = analyst.Analyst()
        self.callback_server = None
        self.callback_expiry = 0
        self.wake = threading.Event()
        STATE.mkdir(parents=True,mode=0o700,exist_ok=True)
        for path in (LIVE, DEMO):
            engine.init(path)
            analyst.prepare(path)
        engine.seed_demo(DEMO)
        series.init(LIVE)
        growth_review.init(LIVE)
        with sqlite3.connect(str(LIVE)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS desktop_alerts (kind TEXT, item TEXT, PRIMARY KEY(kind,item))")
        self.collector = Collector(self.config,LIVE)
        self.notification_error = ""
        self.owner = Account(self.config,LIVE,STATE)
        threading.Thread(target=self.background,name="local-briefs",daemon=True).start()

    def setting(self, body):
        with self.lock:
            new = self.config.copy()
            if "sources" in body:
                new["sources"] = sources(body["sources"])
            if "model" in body:
                if not re.fullmatch(r"[A-Za-z0-9._:/-]{1,110}",str(body["model"])):
                    raise ValueError("请填写已安装的 Ollama 模型名")
                new["model"] = body["model"]
            for k in ("enabled","own_enabled","ai_auto","notify"):
                if k in body:
                    if type(body[k]) is not bool:
                        raise ValueError("开关值无效")
                    new[k] = body[k]
            if new["enabled"] or new["own_enabled"]:
                raise ValueError("付费 X 请求仅支持手动操作。")
            save(new)
            self.config = new
            self.wake.set()
        return {"ok":True}

    def background(self):
        last_attempt = {}
        while True:
            try:
                with self.lock:
                    now = time.time()
                    if self.callback_server and now > self.callback_expiry:
                        self.close_bridge()
                    cfg = self.config.copy()
                if cfg.get("enabled"):
                    data = engine.dashboard(LIVE)
                    briefs = analyst.read(LIVE)
                    if cfg.get("ai_auto") and not self.ai.active:
                        for article in data["news"][:20]:
                            if article["id"] not in briefs and now-last_attempt.get(article["id"],0)>600:
                                if self.ai.submit(LIVE,article,cfg["model"]):
                                    last_attempt[article["id"]] = now
                                break
                    if cfg.get("notify"):
                        self.notify(data)
            except (OSError,sqlite3.Error,ValueError,RuntimeError) as exc:
                print("后台任务遇到错误", type(exc).__name__,file=sys.stderr,flush=True)
            self.wake.wait(8)
            self.wake.clear()

    def notify(self,data):
        now = time.time()
        items = [("official",r,"官方信源更新") for r in data["news"] if r["kind"]=="official"]
        items += [("signal",r,"互动增速提醒") for r in data["signals"] if r["state"]=="hot"]
        with sqlite3.connect(str(LIVE),timeout=10) as db:
            for kind,row,title in items:
                timestamp = row.get("observed_at") or row["created_at"]
                if now-datetime.datetime.fromisoformat(timestamp.replace("Z","+00:00")).timestamp()>900:
                    continue
                if db.execute("INSERT OR IGNORE INTO desktop_alerts VALUES(?,?)",(kind,row["id"])).rowcount:
                    script = 'on run argv\n display notification (item 2 of argv) with title (item 1 of argv)\nend run'
                    try:
                        subprocess.run(["/usr/bin/osascript","-e",script,title+" · @"+row["handle"],row["text"][:120]],
                                       timeout=5,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                        self.notification_error = ""
                    except (OSError,subprocess.SubprocessError):
                        self.notification_error = "桌面通知未提交，请检查 macOS 通知权限。"

    def state(self,demo,archive=False,engage=False):
        path = DEMO if demo else LIVE
        config = self.config
        public = bool(config.get("enabled"))
        return dict(radar=radar.state(path) if archive and not demo else {}, data=engine.dashboard(path, include_public=public or archive), briefs=analyst.read(path) if public or archive else {}, demo=demo,
                    series={} if demo else series.read(LIVE),
                    review=growth_review.current(LIVE) if not demo and not archive else {},
                    engage=self.owner.engagement_state(include_items=engage) if not demo else {},
                    settings={k:config.get(k) for k in ("sources","enabled","own_enabled","model","ai_auto","notify","mode")},
                    collector=self.collector.status() if public else {"state":"stopped","stream":"公开采集已暂停","samples":"仅展示本地历史记录"}, account=self.owner.status(), budget=budget.status(LIVE),
                    notification_error=self.notification_error,
                    ai={"status":self.ai.state,"active":self.ai.active}, observed=time.time())

    def close_bridge(self):
        server,self.callback_server = self.callback_server,None
        if server:
            server.shutdown()
            server.server_close()

    def begin(self):
        with self.lock:
            redirect = urlsplit(self.config["redirect_uri"])
            if (redirect.scheme,redirect.hostname,redirect.path)!=("http","127.0.0.1","/callback"):
                raise ValueError("回调地址必须指向本机 /callback")
            if redirect.port != self.port:
                if not self.callback_server:
                    try:
                        server = LocalServer(("127.0.0.1",redirect.port),Handler)
                    except OSError:
                        raise ValueError("原应用的回调端口正被占用。请暂时退出占用该端口的程序，再连接个人账号。")
                    server.app = self
                    server.bridge = True
                    self.callback_server = server
                    threading.Thread(target=server.serve_forever,daemon=True).start()
                self.callback_expiry = time.time()+650
            return {"url": self.owner.begin()}


class LocalServer(ThreadingHTTPServer):
    daemon_threads = True
    bridge = False
    private_host = None
    private_login = None


class Handler(BaseHTTPRequestHandler):
    server_version = "Growth"
    def log_message(self,*_):
        pass  # OAuth codes, URLs and local session tokens must stay out of logs.

    def send(self,code,data=b"",ctype="application/json; charset=utf-8",headers=None):
        if not isinstance(data,bytes):
            data=json.dumps(data,ensure_ascii=False,allow_nan=False).encode()
        self.send_response(code)
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; frame-ancestors 'none'; style-src 'self' 'unsafe-inline'; script-src 'self'; connect-src 'self'; img-src 'self' data: https://pbs.twimg.com; form-action 'self'; base-uri 'none'")
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers()
        if data: self.wfile.write(data)

    def guarded(self):
        expected = "127.0.0.1:" + str(self.server.server_port)
        host = self.headers.get_all("Host")
        if self.server.private_host:
            # Only the separate Serve backend accepts proxy-authenticated requests.
            if (host not in ([expected], [self.server.private_host], [self.server.private_host + ":443"]) or
                    self.headers.get_all("Tailscale-User-Login") != [self.server.private_login]):
                self.send(403,{"error":"仅限站点所有者的 Tailscale 设备"}); return False
        elif host != [expected]:
            self.send(403,{"error":"仅接受本机地址"}); return False
        return True

    def do_GET(self):
        if not self.guarded(): return
        path=urlsplit(self.path)
        app=self.server.app
        if self.server.bridge and path.path!="/callback":
            self.send(404,{}); return
        if path.path=="/api/health":
            self.send(200,{"service":"x-growth-agent"}); return
        if path.path=="/callback":
            if self.server.private_host:
                self.send(403,{"error":"请在 Mac 本机完成 X 授权"}); return
            fields=parse_qs(path.query)
            try:
                app.owner.callback(fields.get("state",[""])[0],fields.get("code",[""])[0])
                dest="/?account=connected#own"
            except (ValueError, OSError) as exc:
                from urllib.parse import quote
                dest="/?account=error&message="+quote(str(exc)[:200])+"#own"
            self.send(303,b"",headers={"Location":app.origin+dest})
            # Expire the bridge soon; an unrelated callback must not disable an ongoing login.
            if dest.startswith("/?account=connected"):
                app.callback_expiry=0
            return
        assets={"/":("index.html","text/html; charset=utf-8"),"/ui.css":("ui.css","text/css; charset=utf-8"),
                "/ui.js":("ui.js","text/javascript; charset=utf-8")}
        for name in ("compare", "series", "insights", "review", "engage", "radar"):
            assets["/" + name + ".js"] = (name + ".js", "text/javascript; charset=utf-8")
            assets["/" + name + ".css"] = (name + ".css", "text/css; charset=utf-8")
        if path.path == "/api/own/report":
            try:
                self.send(200, growth_review.get_report(LIVE, parse_qs(path.query).get("id", [""])[0]))
            except ValueError as exc:
                self.send(404, {"error": str(exc)})
            return
        if path.path == "/api/own/archive":
            self.send(200, {"posts": engine.archived_own_posts(LIVE)})
            return
        if path.path == "/owner-avatar.jpg":
            uid = str(app.owner.status().get("user_id") or "")
            photo = STATE / "owner" / (uid + ".jpg")
            if uid.isascii() and uid.isdecimal() and photo.is_file():
                self.send(200, photo.read_bytes(), "image/jpeg")
            else:
                self.send(200, b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48"><rect width="48" height="48" fill="#eff3f4"/><circle cx="24" cy="17" r="8" fill="#536471"/><ellipse cx="24" cy="41" rx="16" ry="13" fill="#536471"/></svg>', "image/svg+xml")
            return
        if path.path in assets:
            name,mime=assets[path.path]
            data=(ROOT/"web"/name).read_bytes()
            if name=="index.html": data=data.replace(b"__CSRF__",app.token.encode())
            self.send(200,data,mime); return
        if path.path=="/api/state":
            query = parse_qs(path.query)
            self.send(200,app.state(query.get("demo")==["1"], archive=query.get("archive")==["1"], engage=query.get("engage")==["1"])); return
        self.send(404,{"error":"地址不存在"})

    def do_POST(self):
        if not self.guarded(): return
        app=self.server.app
        origin = "https://" + self.server.private_host if self.server.private_host else app.origin
        if self.server.bridge or self.headers.get_all("Origin")!=[origin] or not hmac.compare_digest(
                self.headers.get("X-Local-Token",""),app.token):
            self.send(403,{"error":"请从复盘看板执行此操作"}); return
        if self.server.private_host and self.path=="/api/authorize":
            self.send(403,{"error":"请在 Mac 本机更新 X 授权"}); return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size<2 or size>48000: raise ValueError("请求大小无效")
            body=json.loads(self.rfile.read(size))
            if not isinstance(body,dict): raise ValueError("请求格式无效")
            if self.path in ("/api/peers/bootstrap", "/api/analyze") and not app.config.get("enabled"):
                self.send(409,{"error":"公开信源采集已停用"}); return
            if self.path=="/api/settings": result=app.setting(body)
            elif self.path=="/api/authorize": result=app.begin()
            elif self.path=="/api/radar": result=radar.run(app.owner,body)
            elif self.path=="/api/engage": result=app.owner.follow_up(body)
            elif self.path=="/api/own/review": result=growth_review.change(LIVE,body)
            elif self.path=="/api/own/report": result=growth_review.save_report(LIVE,body)
            elif self.path=="/api/own/series": result=series.change(LIVE,body)
            elif self.path=="/api/own/followers": result=app.owner.sample_followers()
            elif self.path=="/api/own/sample":
                if "count" in body:
                    raise ValueError("更新方式已改为按时间范围，请刷新页面后再试。")
                result=app.owner.sample_window(body.get("hours"), confirmed=body.get("confirmed",False))
            elif self.path=="/api/sync": result=app.owner.sync()
            elif self.path=="/api/peers/bootstrap": result=peer_bootstrap.bootstrap(LIVE,app.config)
            elif self.path=="/api/analyze":
                path=DEMO if body.get("demo") else LIVE
                row=next((x for x in engine.dashboard(path)["news"] if x["id"]==body.get("id")),None)
                if not row: raise ValueError("找不到这条情报")
                result={"started":app.ai.submit(path,row,app.config["model"])}
            else:
                self.send(404,{}); return
            self.send(200,result)
        except (ValueError,AccountError) as exc:
            self.send(400,{"error":str(exc)[:260]})
        except (sqlite3.Error,OSError):
            self.send(503,{"error":"本地存储或网络暂时不可用，请稍后重试。"})


if __name__=="__main__":
    argparse.ArgumentParser(description="X Growth Agent · 本地看板").parse_args()
    os.umask(0o077)
    httpd=LocalServer(("127.0.0.1",DASH_PORT),Handler)
    httpd.app=Runtime(DASH_PORT)
    private = httpd.app.config.get("tailscale_serve")
    if private:
        private_host, login = private["host"], private["login"]
        if not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net",private_host) or not login:
            raise ValueError("Tailscale 主机名或所有者身份无效")
        backend = LocalServer(("127.0.0.1",SERVE_BACKEND_PORT),Handler)
        backend.app = httpd.app
        backend.private_host, backend.private_login = private_host, login
        threading.Thread(target=backend.serve_forever,daemon=True).start()
    print(httpd.app.origin, flush=True)
    httpd.serve_forever()
