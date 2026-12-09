#!/usr/bin/python3
"""Open the local dashboard; start the background process if needed."""
import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

os.umask(0o077)
root = Path(__file__).resolve().parent
sys.path.insert(0,str(root))
from local_settings import STATE

url = "http://127.0.0.1:8877"
parser = argparse.ArgumentParser(description="双击此文件启动 X Growth Agent。关闭浏览器后，本地服务继续运行。重启后请重新打开。")
parser.add_argument("--background", action="store_true", help="只启动后台服务")
parser.epilog = f"看板 {url}。数据与服务日志保存在 {STATE}。在项目目录运行 python3 app.py 可在前台查看服务。"
options = parser.parse_args()
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def serving():
    try:
        with opener.open(url+"/api/health",timeout=1) as response:
            return response.read(256) == b'{"service": "x-growth-agent"}'
    except OSError:
        return False


if not serving():
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(STATE/"service.log","ab") as log:
        child = subprocess.Popen([sys.executable, str(root/"app.py")],cwd=root, stdin=subprocess.DEVNULL,
                                 stdout=log, stderr=log, start_new_session=True)
    for _ in range(60):
        if serving():
            break
        if child.poll() is not None:
            break
        time.sleep(0.2)
    if not serving():
        sys.exit("无法打开本地服务。请检查 8877 端口和 " + str(STATE/"service.log"))
if not options.background:
    webbrowser.open(url)
